"""Lay out Markdown for the terminal, with rich."""

import html
import io
import os
import re
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from itertools import chain
from string import ascii_letters
from unicodedata import category
from urllib.parse import quote

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock, reference
from markdown_it.rules_inline import StateInline, autolink, escape, html_inline
from markdown_it.token import Token
from rich.cells import cell_len, split_graphemes
from rich.console import Console
from rich.markdown import CodeBlock, Heading, Markdown, Paragraph, TableElement
from rich.segment import Segments
from rich.style import Style
from rich.styled import Styled
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from bumpnotes.display import Block, clean

# Longer lines are hard to read.
WIDEST = 100

# How many characters to lay out, and to make of them. That takes about a second for
# ordinary text.
LIMIT = 1_000_000
# How long the text of one release can be with the addresses that are added. GitHub
# allows half of that.
LONGEST = 250_000
# How many parts of lines rich can make of one release, again for each quote, list and
# table around. That takes up to three seconds.
PARTS = 1_000_000
# Terminals do not take longer ones.
LONGEST_LINK = 2083
# How much space a column needs.
NARROWEST = 5

# Such as how GitHub made the text, which it does not show either. A browser would show
# what comes after "--!>", so that this leaves it alone.
_COMMENTS = re.compile(
    r"\A(?: {0,3}<!--(?!-?>)(?:(?!--!?>).)*-->[ \t]*(?:\n|\Z)(?:[ \t]*\n)*)+", re.DOTALL
)
_PAGE = re.compile(r"https?://[!-~]+", re.IGNORECASE)
# Rich fills each line with spaces, which somebody could copy.
_FILL = re.compile(r"(?: |\x1b\[[0-9;]*m)+$", re.MULTILINE)
# Two of these make a flag.
_FLAG = r"\U0001f1e6-\U0001f1ff"
# Chinese and Japanese have no spaces between the words, so that a line can end after
# nearly every character. These are not at the start or at the end of one.
_WIDE = (
    rf"\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef{_FLAG}"
    r"\U00020000-\U0003ffff"
)
_NOT_FIRST = (
    r",.:;!?)\]}、。，．・：；？！）」』】〕〗〙］｝〉》〜ー々…"
    r"｡､｣”’ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ"
    # A part of the character in front.
    r"\u0300-\u036f\u200d\u20d0-\u20f0\u3099\u309a\uff9e\uff9f\ufe00-\ufe0f"
    r"\U000e0100-\U000e01ef"
)
# Those that are also within a word come first.
_OPENING = r"(\[{“‘"
_NOT_LAST = rf"{_OPENING}（「『【〔〖〘［｛〈《｢"
_NARROW = rf"[^\s{_WIDE}{_NOT_LAST}]++"
_WORD = re.compile(
    rf"[{_NOT_LAST}]*+"
    rf"(?:{_NARROW}(?:[{_OPENING}]++{_NARROW})*+|[{_FLAG}]{{2}}|[^\s{_NOT_LAST}])"
    rf"[{_NOT_FIRST}]*+|[{_NOT_LAST}]++"
)
_BOUND = re.compile(rf"(?=[{_NOT_FIRST}])|(?<=[{_NOT_LAST}])")
# The start of an address, from behind such as "https" or without it, and what can be its
# end. In the name of the server, GitHub looks at nothing from a character outside ASCII.
_SERVER = re.compile(r"://([^\x00-\x7f]|[a-zA-Z0-9](?:\\?[\w.-])*)", re.ASCII)
_WWW = re.compile(r"(?:(?<=[ \t\r\n*_~(])|\A)(www\.(?:\\?[\w.-])*)", re.ASCII)
_EDGE = re.compile(r"[ \t\r\n<]")
# Such as "&amp;".
_REFERENCE = re.compile(r"&#?\w+;", re.ASCII)
# On what comes from the text, and not from rich.
_TEXT = Style(meta={"text": True})
_THEME = Theme({"markdown.code": "cyan", "markdown.code_block": "none"})


class _Parser(MarkdownIt):
    def normalizeLinkText(self, link: str) -> str:
        # As it is written, without decoding it.
        return link

    def normalizeLink(self, url: str) -> str:
        # As GitHub does, and without taking it apart, which can change it.
        return quote(url, safe="!#$%&'()*+,/:;=?@~")


class _Console(Console):
    """Stop when it takes too long, which cannot be told from the text."""

    parts = 0

    def count(self, parts: int) -> None:
        self.parts += parts
        if self.parts > PARTS:
            raise ValueError("this is too much to draw")

    def render_lines(self, *args, **options):
        lines = super().render_lines(*args, **options)
        self.count(sum(map(len, lines)))
        return lines


class _Paragraph(Paragraph):
    def __rich_console__(self, console, options):
        self.text = _broken(self.text, options.max_width)
        yield from super().__rich_console__(console, options)


class _Heading(Heading):
    LEVEL_ALIGN = dict.fromkeys(Heading.LEVEL_ALIGN, "left")

    def __rich_console__(self, console, options):
        self.text = _broken(self.text, options.max_width)
        yield from super().__rich_console__(console, options)


class _CodeBlock(CodeBlock):
    def __rich_console__(self, console, options):
        text = str(self.text).removesuffix("\n")
        code = Syntax(text, self.lexer_name, theme=self.theme, word_wrap=True)
        yield Styled(code, _TEXT)


class _Table(TableElement):
    def __rich_console__(self, console, options):
        assert self.header and self.header.row
        rows = [self.header.row, *(self.body.rows if self.body else [])]
        cells = [[cell.content for cell in row.cells] for row in rows]
        for cell in chain(*cells):
            cell.stylize(_TEXT)
        if len(cells[0]) * NARROWEST > options.max_width:
            # Rich would leave out what is in them.
            yield from (Text(" | ").join(row) for row in cells)
            return
        for table in super().__rich_console__(console, options):
            assert isinstance(table, Table)
            table.show_edge = False
            for column in table.columns:
                # Or a long word would end in an ellipsis.
                column.overflow = "fold"
            yield table


class _Notes(Markdown):
    elements = Markdown.elements | {
        "paragraph_open": _Paragraph,
        "heading_open": _Heading,
        "fence": _CodeBlock,
        "code_block": _CodeBlock,
        "table_open": _Table,
    }

    def __init__(self, tokens: list[Token]) -> None:
        # The colors are those of the terminal.
        super().__init__("", code_theme="ansi_dark", style="none")
        self.parsed = tokens


def lay_out(blocks: Sequence[Block], width: int) -> str:
    """Give the text of the blocks. What cannot be laid out stays as it is."""
    left = LIMIT
    # Several updates can come from one release.
    laid_out = {}
    parts = []
    for heading, text in blocks:
        title, end, rest = heading.partition("\n")
        # This stands out from the headings in the text.
        parts.append(f"\x1b[1;7m{title}\x1b[0m{end}{rest}")
        if not text:
            continue
        if text not in laid_out and len(text) <= left:
            try:
                laid_out[text] = _lay_out(text, min(width, WIDEST))
            except Exception:
                # The text can hold anything, and code in it goes to one of many lexers.
                # Some of them fail when it is nested too deeply.
                laid_out[text] = None
        shown = laid_out.get(text)
        if shown is None or len(shown) > left:
            shown = clean(text)
        left -= len(shown)
        parts.append(shown)
    return "\n\n".join(parts) + "\n"


def _lay_out(text: str, width: int) -> str | None:
    """Give the text as it is shown, or nothing if that is not all of it."""
    console = _Console(
        file=io.StringIO(),
        width=width,
        force_terminal=True,
        color_system="standard",
        no_color=bool(os.environ.get("NO_COLOR")),
        theme=_THEME,
        legacy_windows=False,
        # Some of it comes before the width.
        _environ={},
    )
    text = _COMMENTS.sub("", text)
    tokens = _parser().parse(text if text.strip() else "(no text)")
    tokens = list(_adapt(tokens))
    text = _text(tokens)
    if len(text) > LONGEST:
        return None
    segments = []
    for segment in console.render(_Notes(tokens)):
        segments.append(segment)
        console.count(1)
    styled = [(part.text, part.style) for part in segments if part.style]
    # Rich leaves out what has no space left, such as in many lists within each other.
    shown = "".join(text for text, style in styled if style.meta)
    # Each part of a link has all of its address.
    links = sum(len(style.link or "") for _, style in styled)
    if Counter(text) - Counter(shown) or links > LIMIT:
        return None
    with console.capture() as capture:
        console.print(Segments(segments), crop=False, end="")
    shown = _FILL.sub(lambda match: match[0].replace(" ", ""), capture.get())
    return shown.strip("\n")


def _parser() -> MarkdownIt:
    options = {
        "html": True,
        # What is deeper would be left out. Python gives up long before.
        "maxNesting": sys.maxsize,
        "strikethrough_single_tilde": True,
    }
    parser = _Parser("commonmark", options)
    parser.block.ruler.at("reference", _reference)
    parser.inline.ruler.at("linkify", _address)
    # Where it stops within a text, to see whether there is something else.
    stops = f"{parser.inline.terminator_re.pattern}|{_WWW.pattern}"
    parser.inline.terminator_re = re.compile(stops, re.ASCII)
    parser.inline.ruler.at("autolink", _autolink)
    parser.inline.ruler.at("escape", _escape)
    parser.inline.ruler.at("html_inline", _html)
    parser.inline.ruler.push("bracket", _bracket)
    return parser.enable(["table", "strikethrough", "linkify"])


def _reference(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Find the address of a link, but show a footnote, which can look like one."""
    is_footnote = state.src.startswith("[^", state.bMarks[start] + state.tShift[start])
    return not is_footnote and reference(state, start, end, silent)


def _address(state: StateInline, silent: bool) -> bool:
    """Make a link of an address in the text, as GitHub does."""
    source = state.src
    www = _WWW.match(source, state.pos, state.posMax)
    server = www or _SERVER.match(source, state.pos, state.posMax)
    # If it is silent, it looks for the end of the text of a link, so within brackets.
    if not server or silent or state.linkLevel:
        return False
    # One more, because it could be a part of another word.
    word = re.search(r"[a-zA-Z]*$", source[max(state.pos - 6, 0) : state.pos])
    scheme = word[0] if word and not www else ""
    if not www and (
        scheme.lower() not in ("http", "https", "ftp")
        or category(server[1][0]).startswith(("P", "Zs"))
    ):
        return False
    # GitHub does not look at the last character of the text.
    parts = source[server.start(1) : min(server.end(), state.posMax - 1)].split(".")
    if (www and len(parts) == 1) or (len(parts) <= 11 and "_" in "".join(parts[-2:])):
        return False
    end = _address_end(source, server.start(1), state.posMax)
    text = source[state.pos - len(scheme) : end]
    state.pending = state.pending.removesuffix(scheme)
    link = state.push("link_open", "a", 1)
    link.attrs = {"href": state.md.normalizeLink(f"http://{text}" if www else text)}
    state.push("text", "", 0).content = text
    state.push("link_close", "a", -1)
    state.pos = end
    return True


def _autolink(state: StateInline, silent: bool) -> bool:
    """Make a link of an address within "<" and ">", which can have references."""
    found = autolink(state, silent)
    if found and not silent:
        link, shown, _ = state.tokens[-3:]
        shown.content = _REFERENCE.sub(lambda at: html.unescape(at[0]), shown.content)
        link.attrs = {"href": state.md.normalizeLink(shown.content)}
    return found


def _bracket(state: StateInline, silent: bool) -> bool:
    """Count the open brackets, within which GitHub makes no link of an address."""
    if not silent:
        if state.src[state.pos] == "[":
            state.linkLevel += 1
        elif state.src[state.pos] == "]" and state.linkLevel:
            state.linkLevel -= 1
    return False


def _html(state: StateInline, silent: bool) -> bool:
    # GitHub makes a link of an address behind "<a>" as well.
    level = state.linkLevel
    found = html_inline(state, silent)
    state.linkLevel = level
    return found


def _escape(state: StateInline, silent: bool) -> bool:
    # This would take the first letter of an address.
    next_one = state.src[state.pos + 1 : state.pos + 2]
    return not next_one.isalpha() and escape(state, silent)


def _address_end(text: str, start: int, end: int) -> int:
    if edge := _EDGE.search(text, start, end):
        end = edge.start()
    surplus = text.count(")", start, end) - text.count("(", start, end)
    # What is at its end can belong to the text around it.
    while end > start:
        last = text[end - 1]
        if last == ")" and surplus > 0:
            surplus -= 1
        elif last == ";":
            name = end - 1
            while text[name - 1] in ascii_letters:
                name -= 1
            if name < end - 1 and text[name - 1] == "&":
                end = name
        elif last not in "?!.,:*_~'\"":
            break
        end -= 1
    return end


def _adapt(tokens: Iterable[Token]) -> Iterator[Token]:
    """Have rich show what GitHub does, and nothing that the terminal would act on."""
    # For each link around, its address, and what there is to see of it: something,
    # only another link, or nothing.
    links = []
    for token in tokens:
        if token.type == "image":
            label = clean(_description(token))
            label = _shown(label if _is_visible(label) else "image")
            link = Token("link_open", "a", 1, attrs={"href": token.attrs["src"]})
            if links:
                links[-1][1] = "something"
                yield label
            else:
                yield from _adapt([link, label, Token("link_close", "a", -1)])
            continue
        if token.children is not None:
            token.children = list(_adapt(token.children))
        token.content = clean(token.content)
        if token.type == "link_open":
            address = str(token.attrs["href"])
            if not _PAGE.fullmatch(address):
                address = ""
            elif len(address) > LONGEST_LINK:
                raise ValueError("the terminal would not take the link")
            links.append([address, ""])
            if address:
                yield token
        elif token.type == "link_close":
            address, seen = links.pop()
            if address:
                if seen != "something":
                    yield _shown(f" {address}" if seen else address)
                yield token
            if links and not links[-1][1]:
                links[-1][1] = "a link"
        elif token.type == "softbreak":
            # GitHub keeps the lines of a paragraph apart.
            yield Token("hardbreak", "br", 0)
        elif token.type == "html_block":
            yield Token("paragraph_open", "p", 1)
            yield _shown(token.content.rstrip("\n"))
            yield Token("paragraph_close", "p", -1)
        else:
            if token.type == "html_inline":
                token = _shown(token.content)
            # Rich looks for the language up to the first space.
            token.info = " ".join(token.info.split())
            if links and _is_visible(token.content):
                links[-1][1] = "something"
            yield token


def _description(token: Token) -> str:
    """Give the text of an image."""
    if token.type == "image":
        return "".join(map(_description, token.children or ()))
    return " " if token.type.endswith("break") else token.content


def _is_visible(text: str) -> bool:
    # One at a time, because rich takes no width for what is behind some of them.
    return any(cell_len(char) for char in text if not char.isspace())


def _shown(text: str) -> Token:
    return Token("text", "", 0, content=text)


def _text(tokens: Iterable[Token]) -> str:
    """Give the text of the tokens, without spaces."""
    parts = [
        token.content if token.children is None else _text(token.children)
        for token in tokens
    ]
    return "".join("".join(parts).split())


def _broken(text: Text, width: int) -> Text:
    """Break the lines where rich would only do that at a space."""
    text = text.copy()
    text.expand_tabs()
    lines = []
    for line in text.split():
        plain = line.plain
        breaks = []
        # The end of the word before, and how much of the line there is up to it.
        end = used = 0
        for word in _WORD.finditer(plain):
            size = cell_len(word[0])
            used += cell_len(plain[end : word.start()])
            # What is in front of the first word stays there.
            start = word.start() if end else 0
            if start and used + size > width:
                breaks.append(start)
                used = 0
            end = word.end()
            if used + size > width:
                more, used = _split(plain[start:end], width)
                breaks += [start + offset for offset in more]
            else:
                used += size
        lines += line.divide(breaks)
    broken = Text("\n").join(lines)
    broken.stylize(_TEXT)
    return broken


def _split(word: str, width: int) -> tuple[list[int], int]:
    """Find where to break a long word, and how much of it is on its last line."""
    parts, _ = split_graphemes(word)
    breaks = []
    first = used = 0
    for number, (start, _, size) in enumerate(parts):
        if used + size > width:
            last = number
            while last > first and _BOUND.match(word, parts[last][0]):
                last -= 1
            if last > first:
                start = parts[last][0]
                used = sum(size for _, _, size in parts[last:number])
                first = last
            else:
                used = 0
                first = number
            breaks.append(start)
        used += size
    return breaks, used
