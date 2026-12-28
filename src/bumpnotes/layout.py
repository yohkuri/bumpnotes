"""Lay out Markdown for the terminal, with rich."""

import io
import re
from collections.abc import Iterable, Iterator, Sequence

from markdown_it import MarkdownIt
from markdown_it.token import Token
from rich.cells import cell_len
from rich.console import Console
from rich.markdown import CodeBlock, Heading, Markdown, Paragraph, TableElement
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from bumpnotes.display import Block, clean

# Longer lines are hard to read.
WIDEST = 100

# How many characters to lay out. That takes about a second for ordinary text.
LIMIT = 1_000_000
# Each line of a link has all of its address. Browsers do not take longer ones either.
LONGEST_LINK = 2083
# How much space a column or a list within others needs.
NARROWEST = 5

# Such as how GitHub made the text, which it does not show either. A browser would show
# what comes after "--!>", so that this leaves it alone.
_COMMENTS = re.compile(
    r"\A(?: {0,3}<!--(?!-?>)(?:(?!--!?>).)*-->[ \t]*(?:\n|\Z)(?:[ \t]*\n)*)+", re.DOTALL
)
# Rich fills each line with spaces, which somebody could copy.
_FILL = re.compile(r"(?: |\x1b\[[0-9;]*m)+$", re.MULTILINE)
# Chinese and Japanese have no spaces between the words, so that a line can end after
# nearly every character. These are not at the start or at the end of one.
_WIDE = r"\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef\U00020000-\U0003ffff"
_NOT_FIRST = (
    r",.:;!?)\]}、。，．・：；？！）」』】〕］｝〉》〜ー々…"
    r"ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ"
)
_NOT_LAST = r"(\[{（「『【〔［｛〈《"
_WORD = re.compile(rf"\s*[{_NOT_LAST}]*(?:[{_WIDE}]|[^\s{_WIDE}]+)[{_NOT_FIRST}]*\s*")
_THEME = Theme({"markdown.code": "cyan", "markdown.code_block": "none"})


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
        yield Syntax(
            str(self.text).rstrip("\n"),
            self.lexer_name,
            theme=self.theme,
            word_wrap=True,
        )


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


def lay_out(blocks: Sequence[Block], width: int) -> str | None:
    """Give the text of the blocks, or nothing if it is too long or too deep."""
    if sum(len(text) for _, text in blocks) > LIMIT:
        return None
    parser = _parser()
    # Several updates can come from one release.
    parsed = {
        text: list(_adapt(parser.parse(_COMMENTS.sub("", text) or "(no text)")))
        for _, text in blocks
        if text
    }
    if sum(map(_length_of_links, parsed.values())) > LIMIT:
        return None
    # Rich leaves out what has no space left. A list is two levels.
    deepest = max(
        (token.level for tokens in parsed.values() for token in tokens), default=0
    )
    if (deepest // 2 + 1) * NARROWEST > min(width, WIDEST):
        return None
    console = Console(
        file=io.StringIO(),
        width=min(width, WIDEST),
        force_terminal=True,
        color_system="standard",
        theme=_THEME,
        legacy_windows=False,
    )
    laid_out = {}
    for text, tokens in parsed.items():
        with console.capture() as capture:
            console.print(_Notes(tokens))
        laid_out[text] = _FILL.sub(
            lambda match: match[0].replace(" ", ""), capture.get()
        ).strip("\n")
    parts = []
    for heading, text in blocks:
        title, end, rest = heading.partition("\n")
        # This stands out from the headings in the text.
        parts.append(f"\x1b[1;7m{title}\x1b[0m{end}{rest}")
        if text:
            parts.append(laid_out[text])
    return "\n\n".join(parts) + "\n"


def _parser() -> MarkdownIt:
    # Other HTML than comments is shown as it is. What is nested deeper than that is
    # left out, but never laid out.
    options = {"html": False, "linkify": True, "maxNesting": 100}
    parser = _Parser("commonmark", options)
    assert parser.linkify
    # Only what starts as an address does is one.
    parser.linkify.set({"fuzzy_link": False})
    return parser.enable(["table", "strikethrough", "linkify"])


def _adapt(tokens: Iterable[Token]) -> Iterator[Token]:
    """Have rich show what GitHub does, and nothing that the terminal would act on."""
    in_link = is_shown = False
    for token in tokens:
        if token.children is not None and token.type != "image":
            token.children = list(_adapt(token.children))
        # It can have characters that were written as "&#8238;".
        token.content = clean(token.content)
        if token.type == "link_open":
            in_link = True
            is_shown = _is_page(token.attrs["href"])
            if is_shown:
                yield token
        elif token.type == "link_close":
            if is_shown:
                yield token
            in_link = is_shown = False
        elif token.type == "softbreak":
            # GitHub keeps the lines of a paragraph apart.
            yield Token("hardbreak", "br", 0)
        elif token.type == "image":
            address = token.attrs["src"]
            text = Token("text", "", 0, content=token.content or "image")
            if in_link or not _is_page(address):
                yield text
            else:
                yield Token("link_open", "a", 1, attrs={"href": address})
                yield text
                yield Token("link_close", "a", -1)
        else:
            yield token


def _broken(text: Text, width: int) -> Text:
    """Break the lines where rich would only do that at a space."""
    lines = []
    for line in text.split():
        breaks = []
        used = 0
        for word in _WORD.finditer(line.plain):
            if used and used + cell_len(word[0].rstrip()) > width:
                breaks.append(word.start())
                used = 0
            used += cell_len(word[0])
            if cell_len(word[0].rstrip()) > width:
                # Rich breaks this one, so that only its end is on the last line.
                used %= width
        lines += line.divide(breaks)
    return Text("\n").join(lines)


def _is_page(address: str | float) -> bool:
    address = str(address)
    return len(address) <= LONGEST_LINK and bool(
        re.fullmatch(r"https?://[!-~]+", address, re.IGNORECASE)
    )


def _length_of_links(tokens: Iterable[Token]) -> int:
    return sum(
        len(str(token.attrs.get("href", ""))) + _length_of_links(token.children or ())
        for token in tokens
    )
