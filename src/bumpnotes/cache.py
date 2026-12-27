"""Keep fetched release notes for a while."""

from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from bumpnotes import checked, paths, releases
from bumpnotes.releases import Release, Result

# To be raised as well when other releases would be chosen than before.
FORMAT = 2
# Release notes are still edited after they are published.
LIFETIME = timedelta(days=1)


def fetch(repository: str, old: str, new: str) -> Result:
    """Give the releases from the cache, or from GitHub if that is too old."""
    # Versions can differ only in case, which the names of files often ignore.
    name = sha256(repr((repository, old, new)).encode()).hexdigest()
    # Apart from the records, which can be in the same directory.
    directory = paths.directory("XDG_CACHE_HOME", ".cache") / "releases"
    path = directory / f"{name}.json"
    now = datetime.now(UTC)
    time, before = _load(path) or (now, None)
    if before and timedelta(0) <= now - time < LIFETIME:
        return before
    result = releases.fetch(repository, old, new)
    if before and result.status == "failed":
        return replace(before, reason=result.reason, stale=time)
    # Without the cache, it only takes longer the next time.
    with suppress(OSError):
        if result.releases:
            _save(path, now, result)
        else:
            path.unlink(missing_ok=True)
    return result


def _load(path: Path) -> tuple[datetime, Result] | None:
    try:
        entry = checked.load(path.read_bytes())
    except OSError, checked.DamagedError:
        # It can be fetched again.
        return None
    if entry["format"] != FORMAT:
        return None
    chosen = [Release(**release) for release in entry["releases"]]
    return datetime.fromisoformat(entry["time"]), Result(entry["status"], chosen)


def _save(path: Path, time: datetime, result: Result) -> None:
    entry = {
        "format": FORMAT,
        "time": time.isoformat(),
        "status": result.status,
        "releases": [vars(release) for release in result.releases],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    # Two runs can fetch the same thing at once, so the name has to differ.
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as file:
        file.write(checked.dump(entry))
    Path(file.name).replace(path)
