"""Lay out Markdown for the terminal, with rich."""

import io
import os
import re
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence

from linkify_it import LinkifyIt
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock, reference
from markdown_it.token import Token
from rich.cells import cell_len, chop_cells
from rich.console import Console
from rich.markdown import CodeBlock, Heading, Markdown, Paragraph, TableElement
from rich.segment import Segments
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
# Chinese and Japanese have no spaces between the words, so that a line can end after
# nearly every character. These are not at the start or at the end of one.
_WIDE = r"\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef\U00020000-\U0003ffff"
_NOT_FIRST = (
    r",.:;!?)\]}、。，．・：；？！）」』】〕］｝〉》〜ー々…"
    r"ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ"
    # A part of the character in front.
    r"\u3099\u309a\uff9e\uff9f\ufe00-\ufe0f\U000e0100-\U000e01ef"
)
_NOT_LAST = r"(\[{（「『【〔［｛〈《"
_NARROW = rf"[^\s{_WIDE}{_NOT_LAST}]++"
_WORD = re.compile(
    rf"[{_NOT_LAST}]*+(?:{_NARROW}(?:[{_NOT_LAST}]++{_NARROW})*+|[^\s{_NOT_LAST}])"
    rf"[{_NOT_FIRST}]*+|[{_NOT_LAST}]++"
)
_CLOSING = re.compile(rf"[{_NOT_FIRST}]")
_THEME = Theme({"markdown.code": "cyan", "markdown.code_block": "none"})


class _Links(LinkifyIt):
    def match_at_start(self, text):
        match = super().match_at_start(text)
        if match:
            # As on GitHub. They can be the end of what is around the address.
            match.url = match.url.rstrip("?!.,:*_~'\"")
        return match


class _Parser(MarkdownIt):
    def normalizeLinkText(self, link: str) -> str:
        # As it is written, without decoding it.
        return link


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
        yield Syntax(text, self.lexer_name, theme=self.theme, word_wrap=True)


class _Table(TableElement):
    def __rich_console__(self, console, options):
        assert self.header and self.header.row
        rows = [self.header.row, *(self.body.rows if self.body else [])]
        cells = [[cell.content for cell in row.cells] for row in rows]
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
        super().__init__("", code_theme="ansi_dark")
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
            laid_out[text] = _lay_out(text, min(width, WIDEST))
        shown = laid_out.get(text)
        if shown is None or len(shown) > left:
            shown = clean(text)
        left -= len(shown)
        parts.append(shown)
    return "\n\n".join(parts) + "\n"


def _lay_out(text: str, width: int) -> str | None:
    """Give the text as it is shown, or nothing if that is not all of it."""
    console = Console(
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
    try:
        tokens = list(_adapt(_parser().parse(_COMMENTS.sub("", text) or "(no text)")))
        segments = list(console.render(_Notes(tokens)))
    except Exception:
        # The text can hold anything, and code in it goes to one of many lexers. Some
        # of them fail when it is nested too deeply.
        return None
    shown = "".join(segment.text for segment in segments)
    # Rich leaves out what has no space left, such as in many lists within each other.
    # Each part of a link has all of its address.
    links = sum(len(part.style.link or "") for part in segments if part.style)
    if Counter(_text(tokens)) - Counter(shown) or links > LIMIT:
        return None
    with console.capture() as capture:
        console.print(Segments(segments), crop=False, end="")
    shown = _FILL.sub(lambda match: match[0].replace(" ", ""), capture.get())
    return shown.strip("\n")


def _parser() -> MarkdownIt:
    options = {
        "html": True,
        "linkify": True,
        # What is deeper would be left out. Python gives up long before.
        "maxNesting": sys.maxsize,
        "strikethrough_single_tilde": True,
    }
    parser = _Parser("commonmark", options)
    parser.linkify = _Links()
    # Only what starts as an address does is one.
    parser.linkify.set({"fuzzy_link": False})
    parser.block.ruler.at("reference", _reference)
    return parser.enable(["table", "strikethrough", "linkify"])


def _reference(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Find the address of a link, but show a footnote, which can look like one."""
    is_footnote = state.src.startswith("[^", state.bMarks[start] + state.tShift[start])
    return not is_footnote and reference(state, start, end, silent)


def _adapt(tokens: Iterable[Token]) -> Iterator[Token]:
    """Have rich show what GitHub does, and nothing that the terminal would act on."""
    # The addresses of the links around, and whether there is something to see in them.
    addresses = []
    is_empty = False
    for token in tokens:
        if token.type == "image":
            shown = [
                child.content
                if child.content or not child.type.endswith("break")
                else " "
                for child in token.children or ()
            ]
            label = _shown("".join(shown).strip() or "image")
            link = Token("link_open", "a", 1, attrs={"href": token.attrs["src"]})
            parts = (
                [label] if addresses else [link, label, Token("link_close", "a", -1)]
            )
            yield from _adapt(parts)
            is_empty = False
            continue
        if token.children is not None:
            token.children = list(_adapt(token.children))
        token.content = clean(token.content)
        if token.type == "link_open":
            address = str(token.attrs["href"])
            addresses.append(address if _PAGE.fullmatch(address) else "")
            is_empty = True
            if 0 < len(addresses[-1]) <= LONGEST_LINK:
                yield token
        elif token.type == "link_close":
            address = addresses.pop()
            if address and is_empty:
                yield _shown(address)
            if 0 < len(address) <= LONGEST_LINK:
                yield token
            elif address and not is_empty:
                yield _shown(f" ({address})")
            is_empty = False
        elif token.type == "softbreak":
            # GitHub keeps the lines of a paragraph apart.
            yield Token("hardbreak", "br", 0)
        elif token.type == "html_inline":
            yield _shown(token.content)
            is_empty = False
        elif token.type == "html_block":
            yield Token("paragraph_open", "p", 1)
            yield _shown(token.content.rstrip("\n"))
            yield Token("paragraph_close", "p", -1)
        else:
            # Rich looks for the language up to the first space.
            token.info = " ".join(token.info.split())
            is_empty = is_empty and not token.content.strip()
            yield token


def _shown(text: str) -> Token:
    return Token("text", "", 0, content=text)


def _text(tokens: Iterable[Token]) -> str:
    """Give the text of the tokens, without spaces."""
    parts = [
        _text(token.children) if token.children else token.content for token in tokens
    ]
    return "".join("".join(parts).split())


def _broken(text: Text, width: int) -> Text:
    """Break the lines where rich would only do that at a space."""
    text = text.copy()
    text.expand_tabs()
    lines = []
    for line in text.split():
        breaks = []
        # The start of the line, and the end of what is on it.
        start = end = 0
        plain = line.plain
        used = 0
        for word in _WORD.finditer(plain):
            used += cell_len(plain[end : word.end()])
            if start < word.start() and used > width:
                start = word.start()
                breaks.append(start)
                used = cell_len(word[0])
            end = word.end()
            while used > width:
                # A word that is longer than a line. This is as much of it as fits.
                first = start
                head = chop_cells(plain[start : min(end, start + 4 * width)], width)[0]
                if not head:
                    # Not even one character does.
                    break
                start += len(head)
                if len(head) > 1 and _CLOSING.match(plain, start):
                    start -= 1
                breaks.append(start)
                used -= cell_len(plain[first:start])
        lines += line.divide(breaks)
    return Text("\n").join(lines)
