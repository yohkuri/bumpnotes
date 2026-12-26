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

APPLICATIONS = Path("/Applications")
TIMEOUT = 60

# What is known about one item, as it is stored in a record. A key that is
# missing, unlike one that is None, was not read this time.
type Item = dict[str, Any]


class ReadError(Exception):
    """A command or a file did not give a version."""


@dataclass
class Reading:
    items: dict[str, Item] = field(default_factory=dict)
    # Items that are installed, but whose version could not be read.
    undetermined: set[str] = field(default_factory=set)
    # The kinds, such as "mise", of which nothing could be read.
    failed: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)


def read_installed() -> Reading:
    reading = Reading()
    for kinds, read in ((("formula", "cask"), _read_brew), (("mise",), _read_mise)):
        # Apart from the main reading, so that a failure halfway leaves nothing.
        part = Reading()
        try:
            read(part)
            _check_versions(part)
        except ReadError as error:
            part = Reading(failed=set(kinds), warnings=[str(error)])
        except (AttributeError, LookupError, TypeError) as error:
            warning = f"unexpected output for {' and '.join(kinds)}: {error!r}"
            part = Reading(failed=set(kinds), warnings=[warning])
        reading.items |= part.items
        reading.undetermined |= part.undetermined
        reading.failed |= part.failed
        reading.warnings += part.warnings
    return reading


def _check_versions(reading: Reading) -> None:
    """Keep out of the history what the next run could not compare."""
    for name, item in reading.items.items():
        version, build = item["version"], item.get("build")
        if not (version and isinstance(version, str) and isinstance(build or "", str)):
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
        result = subprocess.run(
            command,
            # A project's own mise.toml would change what mise lists.
            cwd=Path.home(),
            env=_environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT,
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
    listed = _json("brew", "list", "--versions", "--json")
    formulae: dict[str, Any] = {}
    casks: dict[str, Any] = {}
    try:
        info = _json("brew", "info", "--installed", "--json=v2")
        formulae = {formula["name"]: formula for formula in info["formulae"]}
        casks = {cask["token"]: cask for cask in info["casks"]}
    except ReadError as error:
        reading.warnings.append(str(error))

    for entry in _list(listed["formulae"]):
        name = f"formula:{entry['name']}"
        version = entry["linked_version"] or entry["optlinked_version"]
        if version is None:
            reading.undetermined.add(name)
            continue
        reading.items[name] = {"version": version}
        if formula := formulae.get(entry["name"]):
            urls = formula["urls"]
            reading.items[name] |= {
                "dependency": not any(
                    keg["installed_on_request"] for keg in formula["installed"]
                ),
                **_links(
                    formula["homepage"],
                    (urls.get("stable") or {}).get("url"),
                    (urls.get("head") or {}).get("url"),
                ),
            }

    for entry in _list(listed["casks"]):
        if "latest" in entry["versions"]:
            continue
        name = f"cask:{entry['token']}"
        try:
            # Without the metadata, it is unknown whether the cask updates
            # itself, and so whether the version from brew is the right one.
            # The list alone also leaves open which of several versions it is.
            if (cask := casks.get(entry["token"])) is None:
                raise ReadError("no metadata")
            self_updating = bool(cask["auto_updates"] or cask["token"] in _READERS)
            version, build = (
                _app_or_command_version(cask)
                if self_updating
                else (cask["installed"], None)
            )
            if version is None:
                raise ReadError("no version")
        except ReadError:
            reading.undetermined.add(name)
            continue
        reading.items[name] = {
            "version": version,
            "build": build,
            "self_updating": self_updating,
            **_links(cask["homepage"], cask["url"]),
        }


def _app_or_command_version(cask: dict[str, Any]) -> tuple[str, str | None]:
    """Give the display version and the build."""
    if read := _READERS.get(cask["token"]):
        return read()
    # brew takes these from the Info.plist of the installed app.
    if not cask["bundle_short_version"]:
        raise ReadError("no app")
    return cask["bundle_short_version"], cask["bundle_version"]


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


def _links(homepage: str | None, *urls: str | None) -> Item:
    """Give the homepage and the first GitHub repository among the URLs."""
    pattern = r"https?://(?:www\.)?github\.com/([\w.-]+/[\w.-]+)"
    # The download comes first: that is where the releases are.
    for url in (*urls[:1], homepage, *urls[1:]):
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
