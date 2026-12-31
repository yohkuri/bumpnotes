"""Read which versions are installed now, without using the network."""

import json
import os
import plistlib
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.parsers.expat import ExpatError

# Every command imports this module, but only record reads the versions.
lazy from concurrent.futures import ThreadPoolExecutor

from bumpnotes import commands

APPLICATIONS = Path("/Applications")
TIMEOUT = 60
# How a repository on GitHub is written, as a regular expression.
REPOSITORY = r"[\w.-]+/[\w.-]+"

# What is known about one item, as it is stored in a record. A key that is
# missing, unlike one that is None, was not read this time.
type Item = dict[str, Any]


class ReadError(Exception):
    """A command or a file did not give a version."""


@dataclass
class Reading:
    items: dict[str, Item] = field(default_factory=dict)
    # Items that are installed, but whose version could not be read, with the rest
    # of what is known about them.
    undetermined: dict[str, Item] = field(default_factory=dict)
    # The kinds, such as "mise", of which nothing could be read.
    failed: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)
    # Whether brew and mise did all they were asked. An item that is only
    # undetermined does not count against it.
    complete: bool = True


def read_installed() -> Reading:
    reading = Reading()
    with ThreadPoolExecutor() as pool:
        brew = pool.submit(_read, ("formula", "cask"), _read_brew)
        mise = pool.submit(_read, ("mise",), _read_mise)
    for part in (brew.result(), mise.result()):
        reading.items |= part.items
        reading.undetermined |= part.undetermined
        reading.failed |= part.failed
        reading.warnings += part.warnings
        reading.complete &= part.complete
    return reading


def _read(kinds: tuple[str, ...], read: Callable[[Reading], None]) -> Reading:
    """Read these kinds on their own, so that a failure halfway leaves nothing."""
    reading = Reading()
    try:
        read(reading)
        for name, item in list(reading.items.items()):
            if item["version"] == "latest":
                del reading.items[name]
            elif item["version"] is None:
                del reading.items[name]
                known = item.keys() - {"version", "build"}
                reading.undetermined[name] = {key: item[key] for key in known}
        _check_versions(reading)
        return reading
    except ReadError as error:
        warning = str(error)
    except (AttributeError, LookupError, TypeError) as error:
        warning = f"unexpected output for {' and '.join(kinds)}: {error!r}"
    return Reading(failed=set(kinds), warnings=[warning], complete=False)


def _check_versions(reading: Reading) -> None:
    """Keep out of the history what the next run could not compare."""
    for name, item in reading.items.items():
        version, build = item["version"], item.get("build")
        if not (version and isinstance(version, str) and isinstance(build, str | None)):
            raise TypeError(f"{name} has version {version!r} and build {build!r}")


def _list(value: Any) -> list[Any]:
    # An empty object would otherwise pass for a list without entries, and
    # everything would appear to be removed.
    if not isinstance(value, list):
        raise TypeError(f"{value!r} is not a list")
    return value


def _environment() -> dict[str, str]:
    # "mise shell" sets variables like MISE_NODE_VERSION, which would hide the
    # versions in the configuration.
    env = {
        name: value
        for name, value in os.environ.items()
        if not re.fullmatch(r"MISE_.+_VERSION", name)
    }
    return env | {
        "HOMEBREW_NO_ANALYTICS": "1",
        "HOMEBREW_NO_AUTO_UPDATE": "1",
        "MISE_OFFLINE": "1",
    }


def _output(*command: str) -> str:
    name = " ".join(command)
    try:
        result = commands.run(
            command,
            timeout=TIMEOUT,
            # A project's own mise.toml would change what mise lists.
            cwd=Path.home(),
            env=_environment(),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ReadError(f"could not run {name}: {error}") from error
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit status {result.returncode}"
        raise ReadError(f"{name} failed: {detail}")
    return result.stdout


def _json(*command: str) -> Any:
    output = _output(*command)
    try:
        return json.loads(output)
    except ValueError as error:
        raise ReadError(f"{' '.join(command)} did not print JSON: {error}") from error


def _read_brew(reading: Reading) -> None:
    with ThreadPoolExecutor(1) as pool:
        metadata = pool.submit(_json, "brew", "info", "--installed", "--json=v2")
        listed = _json("brew", "list", "--versions", "--json")
    formulae: dict[str, Any] = {}
    casks: dict[str, Any] = {}
    try:
        info = metadata.result()
        formulae = {formula["name"]: formula for formula in info["formulae"]}
        casks = {cask["token"]: cask for cask in info["casks"]}
    except ReadError as error:
        reading.warnings.append(str(error))
        reading.complete = False

    for entry in _list(listed["formulae"]):
        name = f"formula:{entry['name']}"
        try:
            reading.items[name] = _formula(entry, formulae.get(entry["name"]))
        except ReadError:
            reading.undetermined[name] = {}
    for entry in _list(listed["casks"]):
        if entry["versions"] == ["latest"]:
            continue
        name = f"cask:{entry['token']}"
        try:
            reading.items[name] = _cask(casks.get(entry["token"]))
        except ReadError:
            reading.undetermined[name] = {}


def _formula(listed: dict[str, Any], info: dict[str, Any] | None) -> Item:
    version = listed["linked_version"] or listed["optlinked_version"]
    if info is None:
        return {"version": version}
    urls = info["urls"]
    return {
        "version": version,
        "tap": info["tap"],
        "dependency": not any(keg["installed_on_request"] for keg in info["installed"]),
        **_links(
            info["homepage"],
            (urls.get("stable") or {}).get("url"),
            (urls.get("head") or {}).get("url"),
        ),
    }


def _cask(info: dict[str, Any] | None) -> Item:
    # Without the metadata, it is unknown whether the cask updates itself, and
    # so whether the version from brew is the right one. The list alone also
    # leaves open which of several versions it is.
    if info is None:
        raise ReadError("no metadata")
    version, build, self_updating = _cask_version(info)
    return {
        "version": version,
        "build": build,
        "tap": info["tap"],
        "self_updating": self_updating,
        **_links(info["homepage"], info["url"]),
    }


def _cask_version(info: dict[str, Any]) -> tuple[str | None, str | None, bool]:
    """Give the display version, the build, and whether the cask updates itself."""
    if read := _READERS.get(info["token"]):
        return *read(), True
    if info["auto_updates"]:
        # brew takes these from the Info.plist of the installed app.
        return info["bundle_short_version"] or None, info["bundle_version"], True
    return info["installed"], None, False


def _app_version(app: str) -> tuple[str, str | None]:
    path = APPLICATIONS / app / "Contents" / "Info.plist"
    try:
        info = plistlib.loads(path.read_bytes())
        return info["CFBundleShortVersionString"], info.get("CFBundleVersion")
    except (OSError, ValueError, LookupError, ExpatError) as error:
        raise ReadError(f"could not read {path}: {error}") from error


def _command_version(*command: str) -> tuple[str, str | None]:
    output = _output(*command)
    if not (match := re.search(r"[0-9][\w.+-]*\w", output)):
        raise ReadError(f"{' '.join(command)} printed no version")
    return match[0], None


# Casks that update themselves and whose metadata does not name an app.
_READERS: dict[str, Callable[[], tuple[str, str | None]]] = {
    "copilot-cli": lambda: _command_version("copilot", "--version"),
    "tailscale-app": lambda: _app_version("Tailscale.app"),
}


def _links(homepage: str | None, download: str | None, head: str | None = None) -> Item:
    """Give the homepage and the first GitHub repository among the URLs."""
    pattern = rf"https?://(?:www\.)?github\.com/({REPOSITORY})"
    # The download comes first: that is where the releases are.
    for url in (download, homepage, head):
        if url and (match := re.match(pattern, url)):
            repository = match[1].removesuffix(".git")
            return {"homepage": homepage, "repository": repository}
    return {"homepage": homepage, "repository": None}


def _read_mise(reading: Reading) -> None:
    # Tools always have an "@", so this name cannot clash with one.
    reading.items["mise:mise"] = {
        "version": _output("mise", "--version").split()[0],
        **_links("https://mise.jdx.dev", "https://github.com/jdx/mise"),
    }
    tools = _json("mise", "ls", "--current", "--installed", "--json")
    for tool, versions in tools.items():
        for entry in _list(versions):
            name = f"mise:{tool}@{entry['requested_version']}"
            reading.items[name] = {"version": entry["version"]}
