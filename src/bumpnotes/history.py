"""Keep the installed versions, and what changed between two readings."""

import fcntl
import json
import os
import re
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bumpnotes.installed import Item, Reading
from bumpnotes.versions import sort_key

FORMAT = 1

type Record = dict[str, Any]


class HistoryError(Exception):
    """The recorded history cannot be used."""


def state_directory() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "bumpnotes"


@contextmanager
def locked(directory: Path) -> Generator[None]:
    """Hold off other runs, from reading the last record to writing the next."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def load_last(directory: Path) -> Record | None:
    path = max(_paths(directory), default=None)
    return _load(path) if path else None


def load_all(directory: Path) -> list[Record]:
    """Give every record, oldest first."""
    try:
        paths = sorted(_paths(directory))
    except FileNotFoundError:
        return []
    return [_load(path) for path in paths]


def _paths(directory: Path) -> list[Path]:
    # Not glob(), which would take a directory it cannot read for an empty one.
    return [path for path in directory.iterdir() if path.suffix == ".json"]


def _load(path: Path) -> Record:
    try:
        record = json.loads(path.read_bytes())
        if record["format"] == FORMAT:
            record["items"].items()
            return record
    except (AttributeError, LookupError, TypeError, ValueError) as error:
        raise HistoryError(f"{path} is not a record: {error!r}") from error
    raise HistoryError(f"{path} has format {record['format']}, not {FORMAT}")


def next_record(last: Record | None, reading: Reading) -> Record | None:
    """Give the record to write, or None when nothing changed."""
    before: dict[str, Item] = last["items"] if last else {}
    # What was not read this time, such as the metadata, stays as it was.
    items = {name: before.get(name, {}) | new for name, new in reading.items.items()}
    kept = {
        name: item
        for name, item in before.items()
        if name in reading.undetermined or name.partition(":")[0] in reading.failed
    }
    items |= kept
    changes = _changes(before, items) if last else []
    if last and not changes:
        return None
    return {
        "format": FORMAT,
        "time": datetime.now(UTC).isoformat(),
        "changes": changes,
        "undetermined": sorted(kept),
        "items": dict(sorted(items.items())),
    }


def save(directory: Path, record: Record) -> None:
    # The names have to sort in the order of time.
    time = datetime.fromisoformat(record["time"])
    path = directory / f"{time:%Y%m%dT%H%M%S.%fZ}.json"
    # Only one run holds the lock, so a leftover can be overwritten.
    temporary = directory / "record.tmp"
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(record, file, ensure_ascii=False, indent=1)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


def _changes(before: dict[str, Item], after: dict[str, Item]) -> list[Record]:
    changes = []
    for name in sorted(before.keys() | after.keys()):
        old, new = _version(before.get(name)), _version(after.get(name))
        if old != new:
            kind = _kind(name, old, new)
            changes.append({"item": name, "kind": kind, "old": old, "new": new})
    return changes


def _version(item: Item | None) -> Item | None:
    return item and {"version": item["version"], "build": item.get("build")}


def _kind(name: str, old: Item | None, new: Item | None) -> str:
    if old is None:
        return "addition"
    if new is None:
        return "removal"
    before, after = _order(name, old), _order(name, new)
    if name.startswith("formula:") and before == after:
        return "revision"
    return "downgrade" if after < before else "upgrade"


def _order(name: str, item: Item) -> tuple[Any, ...]:
    version = item["version"]
    if name.startswith("formula:"):
        # Leave out the revision that Homebrew appends: 1.0.1 follows 1.0_2.
        version = re.sub(r"_[0-9]+$", "", version)
    return sort_key(version), sort_key(item["build"] or "")
