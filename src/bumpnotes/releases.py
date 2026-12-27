"""Fetch the releases between two versions from GitHub."""

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bumpnotes import commands
from bumpnotes.versions import is_prerelease, sort_key, without_v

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

type Node = dict[str, Any]


class FetchError(Exception):
    """GitHub did not give the releases."""


class AmbiguousError(Exception):
    """The releases may be those of another product."""


@dataclass
class Release:
    tag: str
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
    count = 0
    cursor = None
    reached = complete = False
    try:
        for _ in range(PAGE_LIMIT):
            page = _page(repository, cursor)
            count += len(page["nodes"])
            nodes += (node for node in page["nodes"] if not node["isDraft"])
            before = len(selected)
            selected = select(nodes, old, new)
            # The list goes by when a release was created. A fix to an older
            # series can therefore come before releases that belong in between,
            # so after the old version, go on until a page has none of those.
            if not page["pageInfo"]["hasNextPage"] or (
                reached and len(selected) == before
            ):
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
    old, new = without_v(old), without_v(new)
    candidates = []
    for node in nodes:
        version = _version(node["tagName"], prefix)
        if version:
            # Different spellings can have the same key, so the key alone does
            # not tell that this is the new version.
            is_new = version == new
            key = sort_key(version)
            # Not every project sets the flag on GitHub.
            prerelease = node["isPrerelease"] or is_prerelease(key)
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
    # v2-rc1 has the same prefix as v2, and is not a tag for 1.
    others = [
        node for node in nodes if not _version(node["tagName"], prefix)[:1].isdigit()
    ]
    return bool(_prefixes(others, old))


def _find_prefix(nodes: list[Node], new: str) -> str | None:
    """Give the prefix of the only product that has the new version."""
    prefixes = _prefixes(nodes, new)
    if len(prefixes) > 1:
        # One repository can hold several products.
        raise AmbiguousError
    return prefixes.pop() if prefixes else None


def _prefixes(nodes: list[Node], version: str) -> set[str]:
    """Give what comes before the version in the tags, such as "rust-v"."""
    version = without_v(version)
    prefixes = set()
    for node in nodes:
        tag = node["tagName"]
        if not tag.endswith(version):
            continue
        prefix = tag.removesuffix(version)
        # v11.2.3 is not a tag for 1.2.3.
        if re.search(r"[0-9.]$", prefix):
            continue
        # Projects start or stop using the "v" along the way.
        prefixes.add("" if prefix == "v" else prefix)
    return prefixes


def _version(tag: str, prefix: str) -> str:
    """Give the version in a tag, or nothing if the tag has another prefix."""
    if not prefix:
        return without_v(tag)
    return tag.removeprefix(prefix) if tag.startswith(prefix) else ""


def _page(repository: str, cursor: str | None) -> dict[str, Any]:
    owner, _, name = repository.partition("/")
    command = ["gh", "api", "graphql", "-f", f"query={_QUERY}"]
    command += ["-f", f"owner={owner}", "-f", f"name={name}"]
    if cursor:
        command += ["-f", f"after={cursor}"]
    try:
        result = commands.run(command, timeout=TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise FetchError(f"no answer from gh in {TIMEOUT} seconds") from error
    except OSError as error:
        raise FetchError(f"could not run gh: {error}") from error
    if result.returncode != 0:
        detail = result.stderr.strip() or f"gh had exit status {result.returncode}"
        raise FetchError(detail)
    return json.loads(result.stdout)["data"]["repository"]["releases"]
