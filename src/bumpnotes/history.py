"""Keep the installed versions, and what changed between two readings."""

import fcntl
import json
import os
from collections.abc import Generator, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bumpnotes import paths
from bumpnotes.installed import Item, Reading, check_versions
from bumpnotes.versions import sort_key, without_revision

FORMAT = 1
# The kinds of change that have a number, and the others.
UPDATES = ("upgrade", "downgrade")
_OTHERS = ("revision", "addition", "removal")

type Record = dict[str, Any]


class HistoryError(Exception):
    """The recorded history cannot be used, or not be started."""


def state_directory() -> Path:
    return paths.directory("XDG_STATE_HOME", ".local/state")


@contextmanager
def locked(directory: Path) -> Generator[None]:
    """Hold off other runs, from reading the last record to writing the next."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def load_last(directory: Path) -> Record | None:
    path = max(_files(directory), default=None)
    return _load(path) if path else None


def load_all(directory: Path) -> Iterator[Record]:
    """Give every record, oldest first, without keeping them all in memory."""
    try:
        files = sorted(_files(directory))
    except FileNotFoundError:
        return
    for path in files:
        yield _load(path)


def _files(directory: Path) -> Iterable[Path]:
    # Not glob(), which would take a directory it cannot read for an empty one.
    return (path for path in directory.iterdir() if path.suffix == ".json")


def _load(path: Path) -> Record:
    try:
        record = json.loads(path.read_bytes())
        if record["format"] == FORMAT:
            _check(record)
            return record
    except (AttributeError, LookupError, TypeError, ValueError) as error:
        raise HistoryError(f"{path} is not a record: {error!r}") from error
    raise HistoryError(f"{path} has format {record['format']}, not {FORMAT}")


def _check(record: Record) -> None:
    """Raise an error for what would fail later, or shift the numbers of updates."""
    if datetime.fromisoformat(record["time"]).tzinfo is None:
        raise ValueError("the time has no time zone")
    check_versions(record["items"])
    if not all(isinstance(name, str) for name in record["undetermined"]):
        raise TypeError("not every undetermined item is a name")
    for change in record["changes"]:
        if change["kind"] in UPDATES:
            check_versions({side: change[side] for side in ("old", "new")})
            record["items"][change["item"]]
        elif change["kind"] not in _OTHERS:
            raise ValueError(f"unknown kind of change {change['kind']!r}")


def next_record(last: Record | None, reading: Reading) -> Record | None:
    """Give the record to write, or None when there is nothing new to compare with."""
    if last is None and not reading.complete:
        # What is missing now would look newly installed the next time.
        raise HistoryError(
            "the first record has to be complete, so nothing was recorded"
        )
    before: dict[str, Item] = last["items"] if last else {}
    # What was not read this time, such as the metadata, stays as it was.
    items = {name: before.get(name, {}) | new for name, new in reading.items.items()}
    kept = _not_read(before, reading)
    items |= {name: before[name] for name in kept}
    # Since the first record, these are installed without a known version.
    unknown = set(last["undetermined"]) - before.keys() if last else set()
    still_unknown = _not_read(unknown, reading) if last else reading.undetermined
    # More than the versions counts here. The next record can depend on this one
    # for the rest, such as whether a formula is a dependency.
    if last and items == before and still_unknown == unknown:
        return None
    changes = [
        change
        for change in (_changes(before, items) if last else [])
        # Reading a version for the first time does not make the item new.
        if change["item"] not in unknown
    ]
    time = datetime.now(UTC)
    if last:
        # The records have to stay in order, even when the clock was set back.
        time = max(time, datetime.fromisoformat(last["time"]) + timedelta.resolution)
    return {
        "format": FORMAT,
        "time": time.isoformat(),
        "changes": changes,
        "undetermined": sorted(kept | still_unknown),
        "items": dict(sorted(items.items())),
    }


def _not_read(names: Iterable[str], reading: Reading) -> set[str]:
    """Give those of the names whose version could not be read this time."""
    return {
        name
        for name in names
        if name in reading.undetermined or name.partition(":")[0] in reading.failed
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
    for name in before.keys() | after.keys():
        old, new = _version(before.get(name)), _version(after.get(name))
        if old != new:
            kind = _kind(name, old, new)
            changes.append({"item": name, "kind": kind, "old": old, "new": new})
    return sorted(changes, key=lambda change: change["item"])


def _version(item: Item | None) -> Item | None:
    return item and {"version": item["version"], "build": item.get("build")}


def _kind(name: str, old: Item | None, new: Item | None) -> str:
    if old is None:
        return "addition"
    if new is None:
        return "removal"
    # Without the revision, 1.0.1 follows 1.0_2.
    before = without_revision(name, old["version"])
    after = without_revision(name, new["version"])
    if name.startswith("formula:") and before == after:
        return "revision"
    older = _order(after, new["build"]) < _order(before, old["build"])
    return "downgrade" if older else "upgrade"


def _order(version: str, build: str | None) -> tuple[Any, ...]:
    return sort_key(version), sort_key(build or "")
