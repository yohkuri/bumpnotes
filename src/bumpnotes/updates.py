"""Find the updates in the recorded history."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from itertools import count
from pathlib import Path

from bumpnotes import history
from bumpnotes.installed import Item


class UnknownNumberError(Exception):
    """No update has the number."""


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

    @property
    def requested(self) -> list[Update]:
        """The updates of what is not only a dependency."""
        return [update for update in self.updates if not update.dependency]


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


def since(runs: list[Run], number: int) -> list[Run]:
    """Give the runs from the one that is this many back.

    Only runs that updated more than dependencies count towards the number, but
    the others in between and after them are included.
    """
    for index in range(len(runs) - 1, -1, -1):
        if runs[index].requested:
            number -= 1
            if number == 0:
                return runs[index:]
    return runs


def latest(runs: list[Run]) -> Run | None:
    """Give the last run that updated more than dependencies."""
    return next((run for run in reversed(runs) if run.requested), None)


def find(runs: list[Run], numbers: Iterable[int]) -> list[Update]:
    """Give the updates with these numbers, each once and in the same order."""
    wanted = dict.fromkeys(numbers)
    found = {
        update.number: update
        for run in runs
        for update in run.updates
        if update.number in wanted
    }
    if unknown := [str(number) for number in wanted if number not in found]:
        raise UnknownNumberError(f"there is no update {', '.join(unknown)}")
    return [found[number] for number in wanted]
