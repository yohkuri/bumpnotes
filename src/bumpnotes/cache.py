"""Keep fetched release notes for a while."""

import os
from contextlib import ExitStack, suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from bumpnotes import checked, locks, paths, releases
from bumpnotes.releases import Release, Result
from bumpnotes.sources import Key
lazy from bumpnotes import changelogs

# To be raised as well when other releases would be chosen than before.
FORMAT = 3
# Release notes are still edited after they are published.
LIFETIME = timedelta(days=1)
# The release can still come, but looking for it can take several seconds.
NOT_FOUND_LIFETIME = timedelta(minutes=10)


def fetch(key: Key) -> Result:
    """Give the releases from the cache, or from GitHub if that is too old."""
    path = _path(key)
    with ExitStack() as stack:
        # The preview and the full text can want the same at once. The second one
        # then takes what the first one has fetched.
        try:
            stack.enter_context(locks.locked(path.with_suffix(".lock")))
            writable = True
        except OSError:
            # Without the cache, it only takes longer the next time.
            writable = False
        now = datetime.now(UTC)
        time, before = _load(path, key) or (now, None)
        if before:
            lifetime = LIFETIME if before.releases else NOT_FOUND_LIFETIME
            if timedelta(0) <= now - time < lifetime:
                return before
        source = changelogs if changelogs.is_file(key[0]) else releases
        result = source.fetch(*key)
        if result.status == "failed":
            if before and before.releases:
                return replace(before, reason=result.reason, stale=time)
        elif writable:
            try:
                _save(path, key, result)
            except OSError:
                _drop(path)
        return result


def peek(key: Key) -> Result | None:
    """Give what is in the cache, however old, without asking GitHub."""
    entry = _load(_path(key), key)
    return entry and entry[1]


def _path(key: Key) -> Path:
    # Versions can differ only in case, which the names of files often ignore.
    name = sha256(repr(key).encode()).hexdigest()
    # Apart from the records, which can be in the same directory.
    directory = paths.directory("XDG_CACHE_HOME", ".cache") / "releases"
    return directory / f"{name}.json"


def _load(path: Path, key: Key) -> tuple[datetime, Result] | None:
    try:
        entry = checked.load(path.read_bytes())
    except OSError, checked.DamagedError:
        # It can be fetched again.
        return None
    # The file can have been given the name of another one.
    if entry["format"] != FORMAT or entry["key"] != list(key):
        return None
    chosen = [Release(**release) for release in entry["releases"]]
    result = Result(entry["status"], chosen, entry["reason"])
    return datetime.fromisoformat(entry["time"]), result


def _save(path: Path, key: Key, result: Result) -> None:
    entry = {
        "format": FORMAT,
        "key": key,
        # Fetching can have taken a while.
        "time": datetime.now(UTC).isoformat(),
        "status": result.status,
        "reason": result.reason,
        "releases": [vars(release) for release in result.releases],
    }
    # Only one run holds the lock, so a leftover can be deleted.
    temporary = path.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    # The repository can be a private one.
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with open(descriptor, "wb") as file:
        # Whatever the umask says.
        os.fchmod(descriptor, 0o600)
        file.write(checked.dump(entry))
    temporary.replace(path)


def _drop(path: Path) -> None:
    """Delete what is out of date, or empty it. It would be used again."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        with suppress(OSError):
            path.write_bytes(b"")
