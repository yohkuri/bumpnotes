"""Decide where the release notes of an item come from."""

import re
import tomllib
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from bumpnotes import display, paths
from bumpnotes.installed import REPOSITORY, Item
from bumpnotes.updates import Update
from bumpnotes.versions import without_revision
lazy from bumpnotes import changelogs

# A GitHub repository, or a page to link to instead. The second is for projects
# without releases on GitHub, or whose release text does not say what changed. The
# page of a Markdown file on GitHub is read as a changelog.
_BUILT_IN = {
    "cask:android-studio": "https://developer.android.com/studio/releases",
    "cask:calibre": "https://calibre-ebook.com/whats-new",
    "cask:docker-desktop": "https://docs.docker.com/desktop/release-notes/",
    "cask:ghostty": "https://ghostty.org/docs/install/release-notes",
    "cask:inkscape": "https://inkscape.org/release/",
    "cask:libreoffice": "https://www.libreoffice.org/release-notes/",
    "cask:raycast": "https://www.raycast.com/changelog/macos",
    "cask:tailscale-app": "https://tailscale.com/changelog",
    "cask:visual-studio-code": "https://code.visualstudio.com/updates",
    "formula:fontconfig": "https://gitlab.freedesktop.org/fontconfig/fontconfig/-/blob/main/NEWS",
    "formula:freetype": "https://gitlab.freedesktop.org/freetype/freetype/-/blob/master/docs/CHANGES",
    "formula:ghostscript": "https://ghostscript.readthedocs.io/en/latest/News.html",
    "formula:librsvg": "https://gitlab.gnome.org/GNOME/librsvg/-/releases",
    "formula:lua-language-server": "https://github.com/LuaLS/lua-language-server/blob/master/changelog.md",
    "formula:neovim": "https://github.com/neovim/neovim/blob/v{version}/runtime/doc/news.txt",
    "formula:poppler": "https://gitlab.freedesktop.org/poppler/poppler/-/blob/master/NEWS",
    "formula:sheldon": "https://github.com/rossmacarthur/sheldon/blob/trunk/RELEASES.md",
    "formula:tealdeer": "https://github.com/tealdeer-rs/tealdeer/blob/main/CHANGELOG.md",
    "formula:tmux": "https://github.com/tmux/tmux/blob/{version}/CHANGES",
    "formula:tree": "https://github.com/Old-Man-Programmer/tree/blob/master/CHANGES",
    "formula:wget": "https://gitlab.com/gnuwget/wget/-/blob/master/NEWS",
    "formula:yazi": "https://github.com/sxyazi/yazi/blob/main/CHANGELOG.md",
    "formula:zsh-autosuggestions": "https://github.com/zsh-users/zsh-autosuggestions/blob/master/CHANGELOG.md",
    "formula:zsh-syntax-highlighting": "https://github.com/zsh-users/zsh-syntax-highlighting/blob/master/changelog.md",
    "mise:flutter": "https://docs.flutter.dev/release/release-notes",
    "mise:lua": "https://www.lua.org/versions.html",
    "mise:node": "nodejs/node",
    "mise:python": "https://docs.python.org/release/{version}/whatsnew/changelog.html",
    "mise:uv": "astral-sh/uv",
}

# Without a user name, which could pass for the address.
_LINK = re.compile(
    r"(?ai:https)://(?:[\w.-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?"
    r"(?:[/?#]\S*)?"
)

# A repository or the page of a changelog, and the old and the new version as the
# project itself writes them.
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
            and (re.fullmatch(REPOSITORY, source) or is_link(_expand(source, "1")))
        ):
            raise SourcesError(
                f"{path}: {name!r} is neither an owner/repository nor an https URL"
            )
    return own


def is_link(url: str) -> bool:
    """Tell whether this can be opened, and is shown as it is."""
    if not _LINK.fullmatch(url) or display.clean(url) != url:
        return False
    try:
        # This also checks an address in brackets.
        return urlsplit(url).port != 0
    except ValueError:
        return False


def _is_official(name: str, item: Item) -> bool:
    """Tell whether this cannot be something else by the same name, from another tap."""
    if "tap" in item:
        return (item["tap"] or "").startswith("homebrew/")
    # Old records have no tap. When the repository is missing as well, brew has never
    # told anything about it, such as when the tap is not trusted.
    return name.startswith("mise:") or "repository" in item


def _expand(url: str, version: str) -> str:
    return url.replace("{version}", quote(version, safe="", errors="replace"))


def find(own: dict[str, str], update: Update) -> Source:
    name, item = update.name, update.item
    if name.startswith("mise:"):
        # The series that mise was asked for is not part of the name here. The
        # name of an npm package can have an "@" of its own.
        name = name.rpartition("@")[0] or name
    new = without_revision(name, update.new["version"])
    built_in = _BUILT_IN.get(name, "") if _is_official(name, item) else ""
    if new.startswith("HEAD-") and "{version}" in built_in:
        # That names a commit, and the page is only there for releases.
        built_in = ""
    source = own.get(name) or built_in or item.get("repository")
    if source and "://" not in source:
        url = f"https://github.com/{source}/releases"
    else:
        url = _expand(source, new) if source else item.get("homepage") or ""
        if not is_link(url):
            return Source(None, None)
        source = url if changelogs.is_file(url) else None
    # When only the build differs, no release has the difference.
    if source is None or update.kind == "downgrade" or update.build_only:
        return Source(None, url)
    old = without_revision(name, update.old["version"])
    return Source((source, old, new), url)
