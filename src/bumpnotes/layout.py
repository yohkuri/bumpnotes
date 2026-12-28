"""Lay out Markdown for the terminal, with mdcat."""

import html
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import islice
from string import ascii_letters
from urllib.parse import quote, unquote

from bumpnotes import commands
from bumpnotes.display import Block, clean

# Longer lines are hard to read.
WIDEST = 100

# How many characters to lay out, and how long to wait for one release.
LIMIT = 2_000_000
TIMEOUT = 5

_OPTIONS = ["--ansi", "--local", "--image-protocol=none"]
# Such as how GitHub made the text, which it does not show either. A browser would show
# what comes after "--!>", so that this leaves it alone.
_COMMENTS = re.compile(
    r"\A(?: {0,3}<!--(?!-?>)(?:(?!--!?>).)*-->[ \t]*(?:\n|\Z)(?:[ \t]*\n)*)+", re.DOTALL
)
# What a line in a list or a quote starts with.
_START = r"(?:[ \t>]|[-*+][ \t]|[0-9]+[.)][ \t])*+"
# What mdcat would take for the start of a formula, and leave out, even in code.
_DOLLAR = re.compile(r"(?<!\\)((?:\\\\)*)\$")
# The start of an address, up to the name of the server, with what is in front of it in a
# link.
_ADDRESS = re.compile(
    r"(\]\([\s>]*<?|<(?=[^\s<>]*>))?(?ai:(?<![a-z])https?)://"
    r"(?![._-])((?:[\w.\-\x80-\U0010ffff]|\\[_.-])+)"
)
# Where an address can end, in the text and in a link. "|" can be the end of a cell of a
# table, and "`" that of code.
_EDGE = re.compile(r"[()\[\] \t\n<|`]")
_LINK_EDGE = re.compile(r"\\.|[() \t\n<>|]")
# The same for a definition. It would also show less of a footnote than of other text.
_COLON = re.compile(rf"^({_START}(?:\[\^(?:\\.|[^\]\\])+\])?):")
# Can be below the head of a table, which needs it. mdcat finds out itself, but gets it
# without a ":" at the start.
_RULE = re.compile(rf"({_START})(:-+:?(?:[ \t]*\|[ \t]*:?-+:?)*[ \t]*+\|?[ \t]*)")
_ENTITY = re.compile(
    r"(?<!\\)((?:\\\\)*)&(#(?:[0-9]{1,7}|[xX][0-9a-fA-F]{1,6});|[A-Za-z]+;)"
)
# mdcat gets some of these instead. They are punctuation as well, which matters next to
# "*" and "_", but hardly used. It does not break a line after them.
_STAND_INS = [chr(code) for code in range(0x11660, 0x1166D)]
# GitHub keeps the lines of a paragraph apart, as two spaces do. In front of these is what
# no text has, to find them where they do nothing, such as in code.
_BREAK = "\f  "
# Those that would no longer be what they are with that, or show it: a heading, the end of
# a line of code, a horizontal line, and the line below the head of a table.
_MARKS = re.compile(rf"{_START}(?:[0-9]+[.)]|#{{1,6}}[ \t].*|[-*+_`~|: \t]*)")
_COLOR = r"\x1b\[[0-9;:]*m"
# Each character can have a color of its own.
_COLORS = rf"(?:{_COLOR})*"
# In code, also where mdcat has broken the line.
_ADDED = re.compile(
    rf"\f({_COLORS})  |\f({_COLORS}\n(?:[ │]|{_COLOR})*{_COLOR})   "
    rf"| ({_COLORS}) (?={_COLORS}$)",
    re.MULTILINE,
)
# Colors, and links to web pages.
_STYLE = re.compile(r"(\x1b\[[0-9;:]*m|\x1b\]8;;(?:https?://[!-~]*)?\x1b\\)")
_NO_LINK = "\x1b]8;;\x1b\\"
# Up to its end, or the next one within it.
_LINK = re.compile(r"(\x1b\]8;;[!-~]+\x1b\\)(.*?)(?=\x1b\]8;;)", re.DOTALL)


def lay_out(blocks: Sequence[Block], width: int) -> str | None:
    """Give the text of the blocks, or nothing without mdcat or if that fails."""
    mdcat = shutil.which("mdcat")
    if not mdcat or sum(len(text) for _, text in blocks) > LIMIT:
        return None
    command = [mdcat, *_OPTIONS, f"--columns={min(width, WIDEST)}", "-"]
    # Its configuration can change the text as well. The theme can also be in the
    # environment.
    env = os.environ | {"XDG_CONFIG_HOME": "/var/empty"}

    over = threading.Event()

    def convert(text: str) -> str:
        text, bar, stand_ins = _prepare(text)
        text = commands.filtered(command, text, env, timeout=TIMEOUT, stopped=over)
        return _clean(text, bar, stand_ins)

    # Several updates can come from one release.
    texts = list(dict.fromkeys(text for _, text in blocks if text))
    try:
        # One by one, or a mistake in one would change the next.
        pool = ThreadPoolExecutor()
        try:
            results = {text: pool.submit(convert, text) for text in texts}
            for result in as_completed(results.values()):
                result.result()
        finally:
            # After a failure, nobody needs the others, or has to wait for them.
            over.set()
            pool.shutdown(wait=False, cancel_futures=True)
        converted = {text: result.result() for text, result in results.items()}
    except OSError, ValueError, subprocess.SubprocessError:
        return None
    parts = []
    for heading, text in blocks:
        title, end, rest = heading.partition("\n")
        # mdcat puts the same lines in front of its headings. This stands out from them,
        # and ends what the text before has left open.
        parts.append(f"{_NO_LINK}\x1b[0;1;7m{title}\x1b[0m{end}{rest}")
        if text:
            parts.append(converted[text])
    text = "\n\n".join(parts) + "\n"
    # less ends a link with the line, so that each one gets it again.
    links = _LINK.finditer(text)
    if sum(len(link[1]) * (link[2].count("\n") + 1) for link in links) > LIMIT:
        return None
    return _LINK.sub(
        lambda match: match[1] + match[2].replace("\n", f"{_NO_LINK}\n{match[1]}"), text
    )


def _prepare(text: str) -> tuple[str, str, dict[str, str]]:
    """Have mdcat show what GitHub does. Give what to put back afterwards as well."""
    text = _COMMENTS.sub("", text) or "(no text)"
    # What it can become. Longer numbers are no characters, and can be an error.
    shown = html.unescape(re.sub(r"&#[0-9]{8,}", "", text)).replace("\\", "")
    present = unquote(shown)
    free = (character for character in _STAND_INS if character not in present)
    # It fails if there are not enough.
    dollar, colon, ampersand, star, line = islice(free, 5)
    text = _keep_addresses(text, {"*": star, "_": line})
    text = _DOLLAR.sub(rf"\1{dollar}", text)
    # Not as many as the text has there itself.
    used = set(map(len, re.findall(r"\|( *):", shown)))
    spaces = next(number for number in range(1, WIDEST) if number not in used)
    bar = "|" + " " * spaces
    text = "\n".join(
        f"{rule[1]}{bar}{rule[2]}"
        if (rule := _RULE.fullmatch(row))
        else _COLON.sub(rf"\1{colon}", row)
        for row in text.split("\n")
    )
    # It would become the character itself, such as the start of an escape sequence.
    text = _ENTITY.sub(
        lambda match: (
            match[0]
            if clean(_character(match[2])).strip("\n")
            else f"{match[1]}{ampersand}{match[2]}"
        ),
        text,
    )
    text = "\n".join(map(_end, text.split("\n")))
    # Right at the start, "---" would hide everything up to the next one.
    return (
        f"\n{text}",
        bar,
        {
            dollar: "$",
            colon: ":",
            ampersand: "&",
            star: "*",
            line: "_",
        },
    )


def _keep_addresses(text: str, marks: dict[str, str]) -> str:
    """Replace the marks in what GitHub takes for an address, where they are none."""
    parts = []
    position = 0
    while match := _ADDRESS.search(text, position):
        start = end = match.end()
        if match[1]:
            end = _link_end(text, start)
            # A stand-in in the name of a server would change where the link goes.
            path = text.find("/", start, end)
            start = path if path >= 0 else end
        elif _is_server(match[2]):
            end = _address_end(text, start)
        parts.append(text[position:start])
        parts.append(
            re.sub(
                r"\\.|[*_]", lambda mark: marks.get(mark[0], mark[0]), text[start:end]
            )
        )
        position = end
    return "".join(parts) + text[position:]


def _link_end(text: str, start: int) -> int:
    """Find the end of the address of a link."""
    depth = 0
    for edge in _LINK_EDGE.finditer(text, start):
        if edge[0] == "(":
            depth += 1
        elif edge[0] == ")" and depth:
            depth -= 1
        elif len(edge[0]) == 1:
            return edge.start()
    return len(text)


def _is_server(name: str) -> bool:
    """Tell whether GitHub makes a link of an address with this server in the text."""
    parts = name.split(".")
    return len(parts) > 11 or "_" not in "".join(parts[-2:])


def _address_end(text: str, start: int) -> int:
    """Find the end of what GitHub takes for an address in the text."""
    end = len(text)
    # How many brackets are open.
    round_ones = square_ones = 0
    for edge in _EDGE.finditer(text, start):
        round_ones += (edge[0] == "(") - (edge[0] == ")")
        square_ones += (edge[0] == "[") - (edge[0] == "]")
        # It can be the text of a link.
        if edge[0] not in "()[]" or square_ones < 0:
            end = edge.start()
            break
    # What is at its end can belong to the text around it.
    while end > start:
        last = text[end - 1]
        if last == ";":
            name = end - 1
            while text[name - 1] in ascii_letters:
                name -= 1
            if name < end - 1 and text[name - 1] == "&":
                end = name
        elif last == ")" and round_ones < 0:
            round_ones += 1
        elif last not in "?!.,:*_~'\"":
            break
        end -= 1
    return end


def _end(row: str) -> str:
    if re.search(r"(?<!\\)(?:\\\\)*\\$", row):
        # This does the same already.
        return row
    return row + ("  " if _MARKS.fullmatch(row) else _BREAK)


def _character(entity: str) -> str:
    if entity[0] != "#":
        return html.unescape(f"&{entity}")
    number = entity[1:-1]
    code = int(number[1:], 16) if number[0] in "xX" else int(number)
    return chr(code) if code <= sys.maxunicode else "?"


def _clean(text: str, bar: str, stand_ins: dict[str, str]) -> str:
    text = _ADDED.sub(r"\1\2\3", text)
    # Where the line below the head of a table was none.
    text = re.sub(
        rf"\|((?:{_COLORS} ){{{len(bar) - 1}}})(?={_COLORS}:)",
        lambda match: match[1].replace(" ", ""),
        text,
    )
    parts = _STYLE.split(text)
    parts[::2] = map(clean, parts[::2])
    text = "".join(parts).strip("\n")
    for stand_in, character in stand_ins.items():
        # Links have it in another form.
        text = text.replace(quote(stand_in), character).replace(stand_in, character)
    return text
