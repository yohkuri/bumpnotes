"""Fetch the releases between two versions from GitHub."""

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bumpnotes import commands
from bumpnotes.versions import (
    PRERELEASES,
    SHORT_PRERELEASES,
    is_prerelease,
    sort_key,
    starts_with_digit,
    without_v,
)

PAGE_LIMIT = 10
TIMEOUT = 30

_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    releases(
      first: 100, after: $after, orderBy: {field: CREATED_AT, direction: DESC}
    ) {
      pageInfo { hasNextPage endCursor }
      nodes { tagName isDraft isPrerelease publishedAt url description }
    }
  }
}
"""

_WORDS = "|".join((*PRERELEASES, *SHORT_PRERELEASES))
_STAGE = rf"(?:^|[^a-z])v?(?:{'|'.join(PRERELEASES)})"
# A prefix that already has a part of the version.
_CUT_VERSION = re.compile(
    r"[0-9.]$"  # v11.2.3 for 1.2.3
    rf"|(?:^|[^a-z0-9])v?[0-9][0-9.]*[-_+]?(?:{_WORDS}|build)?[-_.]?$"  # v2-b1.1 for 1.1
    r"|(?:^|[^a-z0-9])v?[0-9]+\.[0-9]"  # v2.0-x-1.1 for 1.1
    r"|[^a-z]build$"  # r2-build1.1 for 1.1, but not build-817 for 817
    rf"|{_STAGE}$",  # Beta1.1 for 1.1, but not nightly-2026 for 2026
    re.IGNORECASE,
)
# A short number can also be the end of alpha-2 or beta-build-2.
_SHORT_VERSION = re.compile(r"[0-9]{1,3}")
_CUT_SHORT = re.compile(rf"{_STAGE}(?:[-_.]?build)?[-_.]?$", re.IGNORECASE)
# A product whose name starts with a digit, such as 2fa-v1.0. 3.8a is a version, and
# so is 1rc1-2.
_PRODUCT = re.compile(
    rf"[0-9]+(?!(?:{_WORDS})(?![a-z]|[-_/@]v))[a-z][a-z0-9_.-]*[-_/@]v?[0-9]",
    re.IGNORECASE,
)

type Node = dict[str, Any]


class FetchError(Exception):
    """GitHub did not give the releases."""


class AmbiguousError(Exception):
    """The releases may be those of another product."""


@dataclass
class Release:
    tag: str
    # Empty if it is not known.
    date: str
    url: str
    # As it was written, so it has to be cleaned before it is shown.
    text: str


@dataclass
class Result:
    # "fetched", "partial", "not found", "failed" or "link only"
    status: str
    # Newest first. The first one is always the release of the new version.
    releases: list[Release] = field(default_factory=list)
    reason: str = ""
    # When this is from, if fetching it again failed.
    stale: datetime | None = None


def fetch(repository: str, old: str, new: str) -> Result:
    """Give the releases after the old version, up to and including the new one."""
    nodes: list[Node] = []
    selected: list[Node] = []
    count = between = 0
    cursor = None
    reached = complete = False
    try:
        for _ in range(PAGE_LIMIT):
            page = _page(repository, cursor)
            count += len(page["nodes"])
            nodes += (node for node in page["nodes"] if not node["isDraft"])
            before = between
            selected = select(nodes, old, new)
            # The new version itself can have more than one tag.
            between = len(selected) - len(select(nodes, new, new))
            # The list goes by when a release was created. A fix to an older
            # series can therefore come before releases that belong in between,
            # so after the old version, go on until a page has none of those.
            if not page["pageInfo"]["hasNextPage"] or (reached and between == before):
                complete = True
                break
            cursor = page["pageInfo"]["endCursor"]
            reached = _has_both(nodes, old, new)
        # At the limit, the old version can still be further on.
        if complete and _is_other_product(nodes, old, new):
            raise AmbiguousError
        releases = [
            Release(
                tag=node["tagName"],
                date=node["publishedAt"][:10],
                url=node["url"],
                text=node["description"] or "",
            )
            for node in selected
        ]
    except FetchError as error:
        return Result("failed", reason=str(error))
    except AmbiguousError:
        return Result("not found", reason="ambiguous tags")
    except (AttributeError, LookupError, TypeError, ValueError) as error:
        return Result("failed", reason=f"unexpected answer: {error!r}")
    if not releases:
        reason = "" if complete else f"in the latest {count} releases"
        return Result("not found", reason=reason)
    return Result("fetched" if complete else "partial", releases)


def select(nodes: list[Node], old: str, new: str) -> list[Node]:
    """Choose the releases in the range, newest first.

    Without a release of the new version itself, there are none: what is in
    between would pass for the notes of the new version.
    """
    prefix = _find_prefix(nodes, new)
    if prefix is None:
        return []
    entries = [
        (version, node["isPrerelease"], node)
        for node in nodes
        if (version := _version(node["tagName"], prefix))
    ]
    return choose(entries, old, new)


def choose[T](entries: list[tuple[str, bool, T]], old: str, new: str) -> list[T]:
    """Choose what has a version in the range, newest first.

    Each entry has its version, and whether it is known to be a prerelease. The new
    version has to be there.
    """
    old, new = without_v(old), without_v(new)
    candidates = []
    for version, is_marked, node in entries:
        # Different spellings can have the same key, so the key alone does
        # not tell that this is the new version.
        is_new = version == new
        key = sort_key(version)
        # Not every project sets the flag on GitHub.
        prerelease = is_marked or is_prerelease(key)
        candidates.append((is_new, key, prerelease, node))
    with_prereleases = any(
        is_new and prerelease for is_new, _, prerelease, _ in candidates
    )
    first, last = sort_key(old), sort_key(new)
    chosen = [
        (is_new, key, node)
        for is_new, key, prerelease, node in candidates
        if is_new or (first < key < last and (with_prereleases or not prerelease))
    ]
    chosen.sort(key=lambda entry: entry[:2], reverse=True)
    return [node for _, _, node in chosen]


def _has_both(nodes: list[Node], old: str, new: str) -> bool:
    prefix = _find_prefix(nodes, new)
    old = without_v(old)
    return prefix is not None and any(
        _version(node["tagName"], prefix) == old for node in nodes
    )


def _is_other_product(nodes: list[Node], old: str, new: str) -> bool:
    """Tell whether only tags with another prefix have the old version."""
    prefix = _find_prefix(nodes, new)
    if prefix is None or _has_both(nodes, old, new):
        return False
    return bool(_prefixes(nodes, old))


def _find_prefix(nodes: list[Node], new: str) -> str | None:
    """Give the prefix of the only product that has the new version."""
    new = without_v(new)
    prefixes = _prefixes(nodes, new)
    if len(prefixes) > 1:
        # One repository can hold several products.
        raise AmbiguousError
    # The tag of the new version can look like that of another product.
    if not prefixes or _PRODUCT.match(new):
        return None
    prefix = prefixes.pop()
    # A short number after another one can be a part of anything. It only shows that
    # there may be another product.
    if _SHORT_VERSION.fullmatch(new) and re.search("[0-9]", prefix):
        return None
    return prefix


def _prefixes(nodes: list[Node], version: str) -> set[str]:
    """Give what comes before the version in the tags, such as "rust-v"."""
    version = without_v(version)
    is_short = _SHORT_VERSION.fullmatch(version)
    is_number = starts_with_digit(version)
    prefixes = set()
    for node in nodes:
        tag = node["tagName"]
        if not tag.endswith(version):
            continue
        prefix = tag.removesuffix(version)
        if _CUT_VERSION.search(prefix) or (is_short and _CUT_SHORT.search(prefix)):
            continue
        # Projects start or stop using the "v" along the way. Before a letter, it is
        # not the one that stands for "version".
        prefixes.add(prefix.removesuffix("v") if is_number else prefix)
    return prefixes


def _version(tag: str, prefix: str) -> str:
    """Give the version in a tag, or nothing if the tag has another prefix."""
    if not tag.startswith(prefix):
        return ""
    rest = tag.removeprefix(prefix)
    version = without_v(rest)
    if version == rest and starts_with_digit(prefix[-1:]):
        # Only the "v" separates the two: tool12.0 is not 2.0 of tool1.
        return ""
    return "" if _PRODUCT.match(version) else version


def _page(repository: str, cursor: str | None) -> dict[str, Any]:
    owner, _, name = repository.partition("/")
    arguments = ["graphql", "-f", f"query={_QUERY}"]
    arguments += ["-f", f"owner={owner}", "-f", f"name={name}"]
    if cursor:
        arguments += ["-f", f"after={cursor}"]
    return json.loads(ask(arguments))["data"]["repository"]["releases"]


def ask(arguments: list[str]) -> str:
    """Give the answer of GitHub."""
    command = ["gh", "api", "--hostname=github.com", *arguments]
    try:
        result = commands.run(command, timeout=TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise FetchError(commands.timeout_message("gh", TIMEOUT)) from error
    except OSError as error:
        raise FetchError(f"could not run gh: {error}") from error
    if result.returncode != 0:
        detail = result.stderr.strip() or commands.status_message(
            "gh", result.returncode
        )
        raise FetchError(detail)
    return result.stdout
