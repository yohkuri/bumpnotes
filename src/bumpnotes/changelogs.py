"""Fetch the part of a changelog between two versions from GitHub."""

import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from bumpnotes import display, releases
from bumpnotes.installed import REPOSITORY
from bumpnotes.releases import AmbiguousError, FetchError, Release, Result
from bumpnotes.versions import PRERELEASES, SHORT_PRERELEASES, Key, sort_key

# Only what reads a file needs this.
lazy from bumpnotes import layout

if TYPE_CHECKING:
    from markdown_it import MarkdownIt
    from markdown_it.token import Token

# How many characters to read, and to make of them. The largest known changelog has two
# million.
LIMIT = 5_000_000
# How long that can take, of the time of the processor. A known one takes a third of a
# second.
SECONDS = 5

# The page of a Markdown file, not in "." or "..". A "/" in the name of a branch looks
# like a directory.
_FILE = re.compile(
    r"(?i:https://github\.com)/(?!(?:[^?#]*/)?(?:\.|%2[eE]){1,2}/)"
    rf"({REPOSITORY})/blob/([^/?#]+)/([^?#]+\.(?i:md|markdown))",
    re.ASCII,
)
_DATE = re.compile(r"(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}(?![0-9])")
_STAGE = (
    rf"(?:{'|'.join(PRERELEASES)}|release\s+candidate|unreleased)(?![a-zA-Z])[0-9]*"
    rf"|(?:{'|'.join(SHORT_PRERELEASES)})\.?[0-9]+(?!\w)"
)
_MONTH = (
    "jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    "|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
# A version, with at most one word before it, such as "Version". A number without a
# dot could be anything, and 1.x, 1.1-1.3 and 1.1 - 1.3 are several.
_VERSION = re.compile(
    r"(?:([^\W\d][\w.&+-]*)\s+)?\[?(?![vV]?[0-9.]+-[vV]?[0-9]{1,3}\.[0-9xX])[vV]?"
    r"([0-9]+(?:\.[0-9]+)++(?:[-+.]?\w++)*+)(?<!\.[xX])(?=[\]\s:,;()/|–—]|\Z)"
    r"(?!\]?\s*(?:[-–—]|(?i:to)\s)\s*\[?[vV]?[0-9]{1,3}\.[0-9xX])"
)
# This makes it another version, if nothing but a date is in between.
_UNSTABLE = re.compile(rf"\b(?:{_STAGE})", re.IGNORECASE)
# Not where a heading is only about something that was not released.
_UNRELEASED = re.compile(r"\A\W*unreleased\b|\bunreleased\W*\Z", re.IGNORECASE)
# What there can be in a heading that only stands for versions, with their dates.
_PARTS = re.compile(
    rf"\b(?:v?[0-9]+(?:\.(?:[0-9]+|[x*]))+[\w.+-]*|v?[0-9]+(?:st|nd|rd|th)?|{_STAGE}"
    rf"|version|release|stable|to|and|{_MONTH})",
    re.IGNORECASE,
)


class TooMuchError(Exception):
    """The file is too much to read."""


@dataclass(frozen=True, eq=False)
class _Heading:
    level: int
    start: int
    end: int
    title: str
    # What is before the version, the version, and the date, if it has one.
    name: str
    version: str
    date: str
    is_released: bool
    # Whether it goes on in words.
    is_prose: bool


def is_file(url: str) -> bool:
    """Tell whether this is the page of a file that can be read here."""
    return _FILE.fullmatch(url) is not None


def fetch(url: str, old: str, new: str) -> Result:
    """Give what the file has after the old version, up to and including the new one."""
    match = _FILE.fullmatch(url)
    assert match
    repository, ref, path = match.groups()
    # What is encoded stays so.
    endpoint = f"repos/{repository}/contents/{quote(path, safe='/%')}"
    endpoint += f"?ref={quote(ref, safe='%')}"
    try:
        text = releases.ask([endpoint, "--header=Accept: application/vnd.github.raw"])
    except FetchError as error:
        return Result("failed", reason=str(error))
    if len(text) > LIMIT:
        return Result("failed", reason="the file is too large")
    try:
        chosen, complete = select(text, old, new)
    except TooMuchError, RecursionError:
        return Result("failed", reason="the file is too much to read")
    except AmbiguousError:
        return Result("not found", reason="ambiguous headings")
    if not chosen:
        return Result("not found", reason="in the changelog")
    return Result(
        "fetched" if complete else "partial",
        [Release(version, date, url, notes) for version, date, notes in chosen],
    )


def select(text: str, old: str, new: str) -> tuple[list[tuple[str, str, str]], bool]:
    """Give the version, the date and the notes of each version in the range.

    Also tell whether nothing can be missing. Versions can have headings of different
    levels: some projects give a patch release a lower one than the others.
    """
    old, new = (re.sub(r"\A[vV](?=[0-9])", "", version) for version in (old, new))
    lines = text.removeprefix("\ufeff").split("\n")
    limit = time.thread_time() + SECONDS
    parser = _parser(limit)
    headings, references = _read(parser, lines)
    versions = _series(headings, new)
    following, gaps = _following(headings, versions)
    # The same can be there twice.
    chosen: dict[tuple[str, str, str], None] = {}
    length = 0
    entries = [(heading.version, False, heading) for heading in versions]
    for heading in releases.choose(entries, old, new):
        after = following.get(heading)
        end = after.start if after else len(lines)
        notes = _notes(parser, lines, heading.end, end, references)
        entry = heading.version, heading.date, notes
        if entry not in chosen:
            length += len(notes)
        if length > LIMIT:
            raise TooMuchError
        chosen[entry] = None
    complete = _is_complete(versions, gaps, sort_key(old), sort_key(new))
    # Nothing else looks at the time after the last rule, which can take long as well.
    _check(limit)
    return list(chosen), complete


def _is_complete(
    versions: list[_Heading], gaps: set[_Heading], first: Key, last: Key
) -> bool:
    """Tell whether no version in the range can be missing."""
    keys = [sort_key(heading.version) for heading in versions]
    # Older versions can be in another file.
    if not any(key <= first for key in keys):
        return False
    for index, heading in enumerate(versions):
        # What is missing is not known, but it is between these two. The oldest version
        # can be at the top.
        around = keys[index : index + 2]
        if (
            heading in gaps
            and max(around) > first
            and (min(around) < last or max(around) == last)
        ):
            return False
    return True


def _following(
    headings: list[_Heading], versions: list[_Heading]
) -> tuple[dict[_Heading, _Heading], set[_Heading]]:
    """Give the heading that ends each version, and after which some can be missing."""
    following: dict[_Heading, _Heading] = {}
    gaps: set[_Heading] = set()
    known = set(versions)
    current = None
    for heading in headings:
        if current and (heading in known or _ends(heading, current)):
            following.setdefault(current, heading)
            if heading not in known and not _UNRELEASED.search(heading.title):
                gaps.add(current)
        if heading in known:
            current = heading
    return following, gaps


def _ends(heading: _Heading, current: _Heading) -> bool:
    """Tell whether a heading that is not that of a version ends the current one.

    One above it does, and so does one beside it that could be a version. Others are
    often a part of it, such as "Bug Fixes". Below it, only one that stands for nothing
    but a version does.
    """
    title = heading.title
    if heading.level < current.level:
        return True
    if not re.search("[0-9]", title) and not _UNRELEASED.search(title):
        return False
    return heading.level == current.level or _only_versions(
        title.removeprefix(current.name)
    )


def _only_versions(text: str) -> bool:
    """Tell whether there is nothing but versions and their dates."""
    return not re.search(r"\w", _PARTS.sub("", text))


def _check(limit: float) -> None:
    if time.thread_time() > limit:
        raise TooMuchError


def _parser(limit: float) -> MarkdownIt:
    parser = layout.Parser({"inline_definitions": True, "store_labels": True})
    # As the notes are laid out, because no mark goes on from one cell to the next.
    parser.enable("table")

    def check(*_) -> bool:
        # Some text makes the parser go through all of it again and again. A signal, as
        # for laying out, does not reach a thread.
        _check(limit)
        return False

    # Before every other rule, wherever they are tried.
    others = ["paragraph", "reference", "blockquote", "list"]
    parser.block.ruler.before("code", "time", check, {"alt": others})
    parser.inline.ruler.before("text", "time", check)
    return parser


def _read(
    parser: MarkdownIt, lines: list[str]
) -> tuple[list[_Heading], dict[str, Any]]:
    """Give the headings, and what the labels of links stand for."""
    env: dict[str, Any] = {"references": {}}
    with parser.reset_rules():
        # Only the headings and the notes that are chosen need it.
        parser.disable("inline")
        tokens = parser.parse("\n".join(lines), env)
    headings = []
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and not token.level:
            assert token.map
            start, end = token.map
            title = _title(parser, tokens[index + 1].content, env)
            level = int(token.tag[1:])
            headings.append(_Heading(level, start, end, title, *_version(title)))
    return headings, env["references"]


def _title(parser: MarkdownIt, content: str, env: dict[str, Any]) -> str:
    """Give the text of a heading as it would be shown."""
    parts: list[Token] = []
    parser.inline.parse(content, parser, env, parts)
    return display.one_line("".join(map(_shown, parts)))


def _shown(part: Token) -> str:
    """Give the text without the marks, and without the address of a link."""
    if part.type == "html_inline":
        return " " if re.match(r"<br\b", part.content, re.IGNORECASE) else ""
    is_space = part.type.endswith("break") or part.type == "image"
    return " " if is_space else part.content


def _version(title: str) -> tuple[str, str, str, bool, bool]:
    """Give the name, the version, the date, and whether it is released and prose."""
    match = _VERSION.match(title)
    if not match:
        return "", "", "", False, False
    name, version = match.groups("")
    rest = title[match.end() :]
    is_prose = not _only_versions(rest)
    is_stage = False
    if stage := _UNSTABLE.search(rest):
        before = rest[: stage.start()]
        # Such as "1.2: Next steps", but not "1.2: RC1 is out".
        is_title = (
            is_prose
            and ":" in before
            and not re.search("[0-9]|unreleased", stage[0], re.IGNORECASE)
        )
        is_stage = _only_versions(before) and not is_title
    is_released = not (
        is_stage or _UNSTABLE.fullmatch(name) or _UNRELEASED.search(title)
    )
    date = _DATE.search(rest)
    return name, version, date[0] if date else "", is_released, is_prose


def _series(headings: list[_Heading], new: str) -> list[_Heading]:
    """Give the headings of the versions of the product that has the new one.

    Without the new one, there are none.
    """
    versions: list[_Heading] = []
    # Those of versions, released or not, that the next one is a part of.
    above: list[_Heading] = []
    for heading in headings:
        above = [
            other
            for other in above
            if other.level < heading.level
            or (other.level == heading.level and not _ends(heading, other))
        ]
        if heading.is_released and all(_is_beside(heading, other) for other in above):
            versions.append(heading)
        if heading.version or _UNRELEASED.search(heading.title):
            above.append(heading)
    names = {heading.name for heading in versions if heading.version == new}
    if len(names) > 1:
        raise AmbiguousError
    return [heading for heading in versions if heading.name in names]


def _is_beside(heading: _Heading, other: _Heading) -> bool:
    """Tell whether a heading below that of a version is one of a version as well.

    It can be about something else, or go on in words about a version. Only a patch
    release, such as 2.0.1 below 2.0, has words as well.
    """
    return heading.name == other.name and (
        not heading.is_prose or heading.version.startswith(f"{other.version}.")
    )


def _notes(
    parser: MarkdownIt,
    lines: list[str],
    start: int,
    end: int,
    references: dict[str, Any],
) -> str:
    """Give these lines, with the addresses of links that are elsewhere in the file."""
    # What is added behind the notes would be a part of a block that is not closed, as
    # this heading is then.
    text = "\n".join([*lines[start:end], "", "# End"])
    tokens = parser.parse(text, {"references": references})
    is_open = tokens[-1].type != "heading_close"
    if not is_open:
        del tokens[-3:]
    # Those at the end are often for the whole file.
    while tokens and tokens[-1].type == "definition":
        last = tokens.pop()
        assert last.map
        end = start + last.map[0]
    own: dict[str, tuple[str, str]] = {}
    for token in tokens:
        if token.type == "definition":
            own.setdefault(token.meta["id"], (token.meta["url"], token.meta["title"]))
    before, after = [], []
    for label in dict.fromkeys(_labels(tokens)):
        first = references[label]
        if label not in own:
            (before if is_open else after).append(_definition(lines, first))
        elif own[label] != (first["href"], first["title"]):
            before.append(_definition(lines, first))
    part = "\n".join(lines[start:end]).strip("\n")
    return "\n\n".join(filter(None, ("\n".join(before), part, "\n".join(after))))


def _labels(tokens: list[Token]) -> Iterator[str]:
    """Give the labels that links and images look up."""
    for token in tokens:
        if token.type in ("link_open", "image") and "label" in token.meta:
            yield token.meta["label"]
        yield from _labels(token.children or [])


def _definition(lines: list[str], reference: dict[str, Any]) -> str:
    """Give a definition as it is written."""
    start, end = reference["map"]
    text = "\n".join(lines[start:end]).strip(" \t\n")
    marks, bracket, rest = text.partition("[")
    # Without the marks of the list or the quote around it.
    quotes = marks.count(">")
    return bracket + re.sub(rf"\n(?:[ \t]*>){{0,{quotes}}}", "\n", rest)
