"""Decide where the release notes of an item come from."""

import re
import tomllib
from dataclasses import dataclass
from urllib.parse import quote

from bumpnotes import paths
from bumpnotes.installed import REPOSITORY
from bumpnotes.updates import Update
from bumpnotes.versions import without_revision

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

# A repository, and the old and the new version as the project itself writes them.
type Key = tuple[str, str, str]


class SourcesError(Exception):
    """The user's own sources cannot be used."""


@dataclass
class Source:
    # What to fetch. None when there is only something to link to.
    key: Key | None
    # None when nothing is known about the item.
    url: str | None


def read_own() -> dict[str, str]:
    """Give the sources that the user has set."""
    path = paths.directory("XDG_CONFIG_HOME", ".config") / "sources.toml"
    try:
        own = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise SourcesError(f"{path} is not valid: {error}") from error
    for name, source in own.items():
        if not (
            isinstance(source, str)
            and re.fullmatch(rf"{REPOSITORY}|https://[^\s/]\S*", source)
        ):
            raise SourcesError(
                f"{path}: {name!r} is neither an owner/repository nor an https URL"
            )
    return own


def find(own: dict[str, str], update: Update) -> Source:
    name, item = update.name, update.item
    if name.startswith("mise:"):
        # The series that mise was asked for is not part of the name here. The
        # name of an npm package can have an "@" of its own.
        name = name.rpartition("@")[0] or name
    new = without_revision(name, update.new["version"])
    source = own.get(name) or _BUILT_IN.get(name) or item.get("repository")
    if source is None:
        homepage = item.get("homepage") or ""
        return Source(None, homepage if homepage.startswith("https://") else None)
    if source.startswith("https://"):
        return Source(None, source.replace("{version}", quote(new)))
    url = f"https://github.com/{source}/releases"
    if update.kind == "downgrade" or item.get("self_updating"):
        return Source(None, url)
    old = without_revision(name, update.old["version"])
    return Source((source, old, new), url)
