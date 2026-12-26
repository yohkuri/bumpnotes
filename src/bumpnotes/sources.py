"""Decide where the release notes of an item come from."""

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from bumpnotes.installed import Item

# A GitHub repository, or a page to link to instead. The second is for projects
# without releases on GitHub, or whose release text is only a link.
_BUILT_IN = {
    "formula:neovim": "https://github.com/neovim/neovim/blob/v{version}/runtime/doc/news.txt",
    "formula:sheldon": "https://github.com/rossmacarthur/sheldon/blob/trunk/RELEASES.md",
    "formula:yazi": "https://github.com/sxyazi/yazi/blob/main/CHANGELOG.md",
    "mise:flutter": "https://docs.flutter.dev/release/release-notes",
    "mise:lua": "https://www.lua.org/versions.html",
    "mise:node": "nodejs/node",
    "mise:python": "https://docs.python.org/release/{version}/whatsnew/changelog.html",
    "mise:uv": "astral-sh/uv",
}


class SourcesError(Exception):
    """The user's own sources cannot be used."""


@dataclass
class Source:
    # None when there is only something to link to.
    repository: str | None
    # None when nothing is known about the item.
    url: str | None


def read_own() -> dict[str, str]:
    """Give the sources that the user has set."""
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    path = Path(base) / "bumpnotes" / "sources.toml"
    try:
        own = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise SourcesError(f"{path} is not valid: {error}") from error
    for name, source in own.items():
        if not (
            isinstance(source, str)
            and re.fullmatch(r"[\w.-]+/[\w.-]+|https://[^\s/]\S*", source)
        ):
            raise SourcesError(
                f"{path}: {name!r} is neither an owner/repository nor an https URL"
            )
    return own


def find(own: dict[str, str], name: str, item: Item, version: str) -> Source:
    # The series that mise was asked for is not part of the name here. The name
    # of an npm package can have an "@" of its own.
    key = name.rpartition("@")[0] or name if name.startswith("mise:") else name
    source = own.get(key) or _BUILT_IN.get(key) or item.get("repository")
    if source is None:
        homepage = item.get("homepage") or ""
        return Source(None, homepage if homepage.startswith("https://") else None)
    if source.startswith("https://"):
        return Source(None, source.replace("{version}", quote(version)))
    return Source(source, f"https://github.com/{source}/releases")
