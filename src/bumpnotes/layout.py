"""Lay out Markdown for the terminal, with rich."""

import io
import os
import re
import signal
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from html.entities import html5
from itertools import chain
from string import ascii_letters
from types import SimpleNamespace
from typing import Any
from unicodedata import category
from urllib.parse import quote

from markdown_it import MarkdownIt, helpers
from markdown_it.common.utils import unescapeAll
from markdown_it.rules_block import (
    StateBlock,
    blockquote,
    html_block,
    reference,
    table,
)
from markdown_it.rules_inline import (
    StateInline,
    autolink,
    escape,
    html_inline,
    image,
)
from markdown_it.token import Token
from pygments.filter import Filter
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

from bumpnotes import commands
from bumpnotes.display import Block, clean

# Longer lines are hard to read.
WIDEST = 100

# How many characters to lay out, and to make of them. That takes about a second for
# ordinary text.
LIMIT = 1_000_000
# How long that can take, of the time of the processor. Some text makes the parser or the
# coloring of code go through all of it again and again, which only the time can tell.
SECONDS = 5
# How long the text of one release can be with the addresses that are added. GitHub
# allows half of that.
LONGEST = 250_000
# How many parts one release can have: those of its Markdown, and then those of the lines
# that rich makes, again for each quote, list and table around. That takes up to three
# seconds. An ordinary release has less than 20,000.
PARTS = 300_000
# How deep a quote can be in others, or half as deep in lists. The parser goes through
# all of the lines again for each one.
DEEPEST = 10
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
    r"\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u200d\u20d0-\u20ff\u3099\u309a\uff9e\uff9f"
    r"\ufe00-\ufe0f\ufe20-\ufe2f\U000e0100-\U000e01ef"
)
# Those that are also within a word come first.
_OPENING = r"(\[{“‘"
_NOT_LAST = rf"{_OPENING}（「『【〔〖〘［｛〈《｢"
_NARROW = rf"[^\s{_WIDE}{_NOT_LAST}]++"
_WORD = re.compile(
    rf"[{_NOT_LAST}]*+"
    rf"(?:{_NARROW}(?:[{_OPENING}]++(?:{_NARROW}|(?=\s|\Z)))*+"
    rf"|[{_FLAG}]{{2}}|[^\s{_NOT_LAST}])"
    rf"[{_NOT_FIRST}]*+|[{_NOT_LAST}]++"
)
_BOUND = re.compile(
    rf"(?=[{_NOT_FIRST}])|(?<=[{_NOT_LAST}])|(?<=[{_FLAG}])(?=[{_FLAG}])"
)
# The start of an address, from behind such as "https" or without it, the name of the
# server, and what can be the end. GitHub looks at nothing in the name from a character
# outside ASCII, and takes the control characters that are no spaces.
_START = r"(?:(?<=[ \t\r\n*_~(])|\A)(?=www\.)"
_BEGIN = re.compile(rf"://|{_START}")
_CONTROL = r"\x01-\x08\x0b\x0e-\x1f\x7f"
_SERVER = re.compile(
    rf"[^\x00-\x7f]|[a-zA-Z0-9{_CONTROL}](?:\\?[\w.{_CONTROL}-])*", re.ASCII
)
_EDGE = re.compile(r"[ \t\r\n<]")
# Such as "&amp;" or "&#38;".
_REFERENCE = re.compile(r"&(?:#([0-9]{1,8})|#[xX]([0-9a-fA-F]{1,8})|([a-zA-Z0-9]+));")
# What GitHub does not take in one, other than what is too high.
_NO_CHARACTERS = {*range(0xD800, 0xE000), 0xFFFE, 0xFFFF}
# The address of a link, up to the next space. Without a limit, looking for it again and
# again would take too long.
_DESTINATION = re.compile(
    rf"(?![<)])[^\x00-\x20\x7f]{{1,{LONGEST_LINK}}}+(?![^\x00-\x20\x7f])"
)
# With what is behind a backslash, which is no bracket.
_ROUND = re.compile(r"\\.|[()]")
# Set while the description of an image is read.
_IMAGE = "image"
# GitHub takes "<!" as text if there is no word in capital letters behind it.
_DECLARATION = re.compile(r"<!(?=[a-zA-Z])(?![A-Z]+[ \t\n\r\f\v])")
# On what comes from the text, and not from rich.
_TEXT = Style(meta={"text": True})
_THEME = Theme({"markdown.code": "cyan", "markdown.code_block": "none"})


class _TooLong(BaseException):
    """Not one that a library would catch."""


class Parser(MarkdownIt):
    def __init__(self, options: dict[str, Any]) -> None:
        # What is deeper would be left out. Python gives up long before.
        super().__init__("commonmark", {"maxNesting": sys.maxsize} | options)
        self.block.ruler.at("reference", _reference)
        self.helpers = SimpleNamespace(**vars(helpers))
        self.helpers.parseLinkDestination = _destination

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


class _Once(Filter):
    """Stop a lexer that gives some of the code again, such as where it does not end."""

    def filter(self, lexer, stream):
        left = self.options["length"]
        for kind, text in stream:
            left -= len(text)
            if left < 0:
                raise ValueError("this is more than the code")
            yield kind, text


class _Code(Syntax):
    @property
    def lexer(self):
        lexer = super().lexer
        if lexer:
            # With the end of the last line, which rich adds.
            lexer.add_filter(_Once(length=len(self.code) + 1))
        return lexer


class _CodeBlock(CodeBlock):
    def __rich_console__(self, console, options):
        # Rich would do the same with the tabs, but only later.
        text = str(self.text).removesuffix("\n").expandtabs(4)
        code = _Code(text, self.lexer_name, theme=self.theme, word_wrap=True)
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
        for drawn in super().__rich_console__(console, options):
            assert isinstance(drawn, Table)
            drawn.show_edge = False
            for column in drawn.columns:
                # Or a long word would end in an ellipsis.
                column.overflow = "fold"
            yield drawn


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
    seconds = float(SECONDS)
    # Several updates can come from one release.
    laid_out = {}
    parts = []
    for heading, text in blocks:
        title, end, rest = heading.partition("\n")
        # This stands out from the headings in the text.
        parts.append(f"\x1b[1;7m{title}\x1b[0m{end}{rest}")
        if not text:
            continue
        if text not in laid_out and len(text) <= left and seconds:
            laid_out[text], seconds = _in_time(text, min(width, WIDEST), seconds)
        shown = laid_out.get(text)
        if shown is None or len(shown) > left:
            shown = clean(text)
        left -= len(shown)
        parts.append(shown)
    return "\n\n".join(parts) + "\n"


def _in_time(text: str, width: int, seconds: float) -> tuple[str | None, float]:
    """Give the text as it is shown, or nothing, and how much of the time is left."""
    shown = None
    is_done = False

    def stop(*_) -> None:
        if not is_done:
            raise _TooLong

    try:
        with commands.handled(signal.SIGPROF, stop):
            try:
                # Again and again, because what is raised within a callback gets lost.
                signal.setitimer(signal.ITIMER_PROF, seconds, 0.1)
                shown = _lay_out(text, width)
            except Exception:
                # The text can hold anything, and code in it goes to one of many lexers.
                # Some of them fail when it is nested too deeply.
                pass
            finally:
                is_done = True
                seconds, _ = signal.setitimer(signal.ITIMER_PROF, 0)
    except _TooLong:
        return None, 0
    return shown, seconds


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
    text = _COMMENTS.sub("", text.removeprefix("\ufeff"))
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
    if Counter("".join(text.split())) - Counter(shown) or links > LIMIT:
        return None
    with console.capture() as capture:
        console.print(Segments(segments), crop=False, end="")
    shown = _FILL.sub(lambda match: match[0].replace(" ", ""), capture.get())
    return shown.strip("\n")


def _parser() -> MarkdownIt:
    options = {
        "html": True,
        "strikethrough_single_tilde": True,
    }
    parser = Parser(options)
    # With what each of them can end.
    for name, rule, others in (
        ("table", _table, ["paragraph", "reference"]),
        ("blockquote", _quote, ["paragraph", "reference", "blockquote", "list"]),
        ("html_block", _html_block, ["paragraph", "reference", "blockquote"]),
    ):
        parser.block.ruler.at(name, rule, {"alt": others})
    parser.inline.ruler.at("linkify", _address)
    # Where it stops within a text, to see whether there is something else.
    stops = f"{parser.inline.terminator_re.pattern}|{_START}"
    parser.inline.terminator_re = re.compile(stops, re.ASCII)
    parser.inline.ruler.at("autolink", _autolink)
    parser.inline.ruler.at("escape", _escape)
    parser.inline.ruler.at("html_inline", _html)
    parser.inline.ruler.at("image", _image)
    parser.inline.ruler.push("bracket", _bracket)
    return parser.enable(["table", "strikethrough", "linkify"])


def _destination(text: str, start: int, end: int):
    """Find the address of a link, where GitHub takes brackets that are not closed."""
    found = helpers.parseLinkDestination(text, start, end)
    rest = None if found.ok else _DESTINATION.match(text, start, end)
    if rest and not _is_nested_too_deeply(rest[0]):
        found.ok, found.pos, found.str = True, rest.end(), unescapeAll(rest[0])
    return found


def _is_nested_too_deeply(address: str) -> bool:
    """Tell whether more brackets are open at once than GitHub takes."""
    level = 0
    for found in _ROUND.finditer(address):
        level += {"(": 1, ")": -1}.get(found[0], 0)
        if level > 32:
            return True
    return False


def _reference(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Find the address of a link, but show a footnote, which can look like one."""
    is_footnote = state.src.startswith("[^", state.bMarks[start] + state.tShift[start])
    return not is_footnote and reference(state, start, end, silent)


def _table(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Find a table. A short one can have many cells, because its rows are filled up."""
    found = table(state, start, end, silent)
    if len(state.tokens) > PARTS:
        raise ValueError("this is too much to draw")
    return found


def _quote(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Find a quote, and stop before many within each other take too long."""
    # If it is silent, it only looks for the end of what is in front.
    if not silent and state.level > DEEPEST and blockquote(state, start, end, True):
        raise ValueError("this is too deep")
    return blockquote(state, start, end, silent)


def _html_block(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    # At the start of a line, GitHub only looks at the first letter behind "<!".
    at = state.bMarks[start] + state.tShift[start]
    is_text = state.src.startswith("<!", at) and state.src[at + 2 : at + 3].islower()
    return not is_text and html_block(state, start, end, silent)


def _address(state: StateInline, silent: bool) -> bool:
    """Make a link of an address in the text, as GitHub does."""
    source = state.src
    # If it is silent, it looks for the end of the text of a link, so within brackets.
    if silent or state.linkLevel or _IMAGE in state.env:
        return False
    begin = _BEGIN.match(source, state.pos, state.posMax)
    server = begin and _SERVER.match(source, begin.end(), state.posMax)
    if not begin or not server:
        return False
    www = not begin[0]
    # One more, because it could be a part of another word.
    word = re.search(r"[a-zA-Z]*$", source[max(state.pos - 6, 0) : state.pos])
    scheme = word[0] if word and not www else ""
    if not www and (
        scheme.lower() not in ("http", "https", "ftp")
        or category(server[0][0]).startswith(("P", "Zs"))
    ):
        return False
    # GitHub does not look at the last character of the text.
    parts = source[server.start() : min(server.end(), state.posMax - 1)].split(".")
    if (www and len(parts) == 1) or (len(parts) <= 11 and "_" in "".join(parts[-2:])):
        return False
    end = _address_end(source, server.start(), state.posMax)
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
        shown.content = _REFERENCE.sub(_character, shown.content)
        link.attrs = {"href": state.md.normalizeLink(shown.content)}
    return found


def _character(reference: re.Match[str]) -> str:
    """Give what a reference stands for. In Python, some stand for something else."""
    decimal, hexadecimal, name = reference.groups()
    if name:
        return html5.get(f"{name};", reference[0])
    code = int(decimal) if decimal else int(hexadecimal, 16)
    is_valid = 0 < code <= sys.maxunicode and code not in _NO_CHARACTERS
    return chr(code) if is_valid else "\ufffd"


def _image(state: StateInline, silent: bool) -> bool:
    # GitHub makes no link of an address in the description of an image either.
    outside = _IMAGE not in state.env
    state.env[_IMAGE] = True
    found = image(state, silent)
    if outside:
        del state.env[_IMAGE]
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
    if _DECLARATION.match(state.src, state.pos, state.posMax):
        return False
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
    """Give the text of the tokens."""
    return "".join(
        token.content if token.children is None else _text(token.children)
        for token in tokens
    )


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
