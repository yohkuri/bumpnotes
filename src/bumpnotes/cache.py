"""Keep fetched release notes for a while."""

import json
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from bumpnotes import paths, releases
from bumpnotes.releases import Release, Result

# To be raised as well when other releases would be chosen than before.
FORMAT = 1
# Release notes are still edited after they are published.
LIFETIME = timedelta(days=1)


def fetch(repository: str, old: str, new: str) -> Result:
    """Give the releases from the cache, or from GitHub if that is too old."""
    name = quote(f"{repository}@{old}..{new}", safe="@")
    path = paths.directory("XDG_CACHE_HOME", ".cache") / f"{name}.json"
    now = datetime.now(UTC)
    time, before = _load(path) or (now, None)
    if before and timedelta(0) <= now - time < LIFETIME:
        return before
    result = releases.fetch(repository, old, new)
    if before and result.status == "failed":
        return replace(before, reason=result.reason, stale=time)
    if result.releases:
        # Without the cache, it only takes longer the next time.
        with suppress(OSError):
            _save(path, now, result)
    return result


def _load(path: Path) -> tuple[datetime, Result] | None:
    try:
        entry = json.loads(path.read_bytes())
        if entry["format"] != FORMAT:
            return None
        chosen = [Release(**release) for release in entry["releases"]]
        return datetime.fromisoformat(entry["time"]), Result(entry["status"], chosen)
    except OSError, LookupError, TypeError, ValueError:
        # It can be fetched again.
        return None


def _save(path: Path, time: datetime, result: Result) -> None:
    entry = {
        "format": FORMAT,
        "time": time.isoformat(),
        "status": result.status,
        "releases": [vars(release) for release in result.releases],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    # Two runs can fetch the same thing at once, so the name has to differ.
    with NamedTemporaryFile(
        "w", dir=path.parent, suffix=".tmp", delete=False, encoding="utf-8"
    ) as file:
        json.dump(entry, file, indent=1)
    Path(file.name).replace(path)
