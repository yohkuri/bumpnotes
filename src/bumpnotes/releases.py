"""Fetch the releases between two versions from GitHub."""

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bumpnotes.versions import is_prerelease, sort_key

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
    """The new version has tags of more than one kind."""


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
    cursor = None
    reached = complete = False
    try:
        for _ in range(PAGE_LIMIT):
            page = _page(repository, cursor)
            nodes += page["nodes"]
            # The list goes by when a release was created. A fix to an older
            # series can therefore come before releases that belong in between,
            # so read one more page after the one that has the old version.
            if reached or not page["pageInfo"]["hasNextPage"]:
                complete = True
                break
            cursor = page["pageInfo"]["endCursor"]
            reached = _has_both(nodes, old, new)
        releases = [
            Release(
                tag=node["tagName"],
                date=node["publishedAt"][:10],
                url=node["url"],
                text=node["description"] or "",
            )
            for node in select(nodes, old, new)
        ]
    except FetchError as error:
        return Result("failed", reason=str(error))
    except AmbiguousError:
        return Result("not found", reason="ambiguous tags")
    except (AttributeError, LookupError, TypeError, ValueError) as error:
        return Result("failed", reason=f"unexpected answer: {error!r}")
    if not releases:
        reason = "" if complete else f"in the latest {len(nodes)} releases"
        return Result("not found", reason=reason)
    return Result("fetched" if complete else "partial", releases)


def select(nodes: list[Node], old: str, new: str) -> list[Node]:
    """Choose the releases in the range, newest first.

    Without a release of the new version itself, there are none: what is in
    between would pass for the notes of the new version.
    """
    nodes = [node for node in nodes if not node["isDraft"]]
    prefix = _find_prefix(nodes, new)
    if prefix is None:
        return []
    old, new = _bare(old), _bare(new)
    # Not every project sets the flag on GitHub.
    prereleases = {
        node["tagName"]
        for node in nodes
        if node["isPrerelease"] or is_prerelease(_version(node["tagName"], prefix))
    }
    with_prereleases = any(
        node["tagName"] in prereleases
        for node in nodes
        if _version(node["tagName"], prefix) == new
    )
    first, last = sort_key(old), sort_key(new)
    chosen = []
    for node in nodes:
        version = _version(node["tagName"], prefix)
        # Different spellings can have the same key, so the key alone does not
        # tell that this is the new version.
        if version == new or (
            version[:1].isdigit()
            and first < sort_key(version) < last
            and (with_prereleases or node["tagName"] not in prereleases)
        ):
            chosen.append((version == new, sort_key(version), node))
    chosen.sort(key=lambda entry: entry[:2], reverse=True)
    return [node for _, _, node in chosen]


def _has_both(nodes: list[Node], old: str, new: str) -> bool:
    prefix = _find_prefix([node for node in nodes if not node["isDraft"]], new)
    return prefix is not None and any(
        _version(node["tagName"], prefix) == _bare(old) for node in nodes
    )


def _find_prefix(nodes: list[Node], new: str) -> str | None:
    """Give what comes before the version in the tags, such as "rust-v"."""
    version = _bare(new)
    prefixes = set()
    for node in nodes:
        tag = node["tagName"]
        if tag.endswith(version):
            prefix = tag.removesuffix(version)
            # v11.2.3 is not a tag for 1.2.3.
            if not re.search(r"[0-9.]$", prefix):
                # Projects start or stop using the "v" along the way.
                prefixes.add("" if prefix == "v" else prefix)
    if len(prefixes) > 1:
        # One repository can hold several products.
        raise AmbiguousError
    return prefixes.pop() if prefixes else None


def _version(tag: str, prefix: str) -> str:
    """Give the version in a tag, or nothing if the tag has another prefix."""
    if not prefix:
        return _bare(tag)
    return tag.removeprefix(prefix) if tag.startswith(prefix) else ""


def _bare(version: str) -> str:
    return re.sub(r"^v(?=[0-9])", "", version)


def _page(repository: str, cursor: str | None) -> dict[str, Any]:
    owner, _, name = repository.partition("/")
    command = ["gh", "api", "graphql", "-f", f"query={_QUERY}"]
    command += ["-f", f"owner={owner}", "-f", f"name={name}"]
    if cursor:
        command += ["-f", f"after={cursor}"]
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT,
        )
    except subprocess.TimeoutExpired as error:
        raise FetchError(f"no answer from gh in {TIMEOUT} seconds") from error
    except OSError as error:
        raise FetchError(f"could not run gh: {error}") from error
    if result.returncode != 0:
        detail = result.stderr.strip() or f"gh had exit status {result.returncode}"
        raise FetchError(detail)
    return json.loads(result.stdout)["data"]["repository"]["releases"]
