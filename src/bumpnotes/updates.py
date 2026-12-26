"""Find the updates in the recorded history."""

from dataclasses import dataclass
from datetime import datetime
from itertools import count
from pathlib import Path

from bumpnotes import history
from bumpnotes.installed import Item


@dataclass
class Update:
    """An upgrade or a downgrade."""

    # Counted from the first record on, so it stays the same as records are
    # added, but not when one is deleted. It is for choosing an update, not for
    # storing anything under.
    number: int
    name: str
    kind: str
    old: Item
    new: Item
    # What the same record says about the item. A later one may differ.
    item: Item

    @property
    def dependency(self) -> bool:
        return self.item.get("dependency") is True


@dataclass
class Run:
    """What one record says has changed."""

    time: datetime
    updates: list[Update]
    revisions: int


def read_runs(directory: Path) -> list[Run]:
    """Give every record, oldest first, with its updates numbered."""
    numbers = count(1)
    runs = []
    for record in history.load_all(directory):
        changes = record["changes"]
        updates = [
            Update(
                number=next(numbers),
                name=change["item"],
                kind=change["kind"],
                old=change["old"],
                new=change["new"],
                item=record["items"][change["item"]],
            )
            for change in changes
            if change["kind"] in ("upgrade", "downgrade")
        ]
        revisions = sum(change["kind"] == "revision" for change in changes)
        runs.append(Run(datetime.fromisoformat(record["time"]), updates, revisions))
    return runs


def latest(runs: list[Run], number: int) -> list[Run]:
    """Give the runs since the one that is this many back.

    Only runs that updated more than dependencies count towards the number, but
    the others in between and after them are included.
    """
    counted = [
        index
        for index, run in enumerate(runs)
        if not all(update.dependency for update in run.updates)
    ]
    return runs[counted[-number] :] if len(counted) >= number else runs
