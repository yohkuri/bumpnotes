"""Find the updates in the recorded history."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from itertools import count
from pathlib import Path

from bumpnotes import history
from bumpnotes.installed import Item

# The kinds of change that get a number, and those that list shows or counts.
UPDATES = {"upgrade", "downgrade"}
LISTED = UPDATES | {"revision"}


class UnknownNumberError(Exception):
    """No update has the number."""


class ChangedHistoryError(Exception):
    """The numbers do not stand for the same updates any more."""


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
    def build_only(self) -> bool:
        return self.old["version"] == self.new["version"]

    @property
    def dependency(self) -> bool:
        return self.item.get("dependency") is True


@dataclass
class Run:
    """What one record says has changed."""

    time: datetime
    updates: list[Update]
    # The items of which only the revision has changed.
    revisions: list[str]

    def visible(self, *, dependencies: bool = False) -> list[Update]:
        """Give the updates, without those of what is only a dependency by default."""
        if dependencies:
            return self.updates
        return [update for update in self.updates if not update.dependency]


def read_runs(directory: Path) -> list[Run]:
    """Give every record, oldest first, with its updates numbered."""
    return list(_runs(directory))


def read_run(directory: Path, time: datetime) -> Run:
    """Give the record of this time, without keeping the others in memory."""
    for run in _runs(directory):
        if run.time == time:
            return run
    raise history.HistoryError("the record is not there any more")


def _runs(directory: Path) -> Iterator[Run]:
    numbers = count(1)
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
            if change["kind"] in UPDATES
        ]
        revisions = [
            change["item"] for change in changes if change["kind"] == "revision"
        ]
        yield Run(datetime.fromisoformat(record["time"]), updates, revisions)


def position(runs: list[Run]) -> str:
    """Tell which runs these are, to compare a later reading with."""
    times = " ".join(run.time.isoformat() for run in runs)
    return f"{len(runs)} {sha256(times.encode()).hexdigest()}"


def check_position(runs: list[Run], given: str) -> None:
    """Refuse a history in which more has changed than new records at the end."""
    number = given.partition(" ")[0]
    if not number.isdecimal() or position(runs[: int(number)]) != given:
        raise ChangedHistoryError("the history has changed, so start browse again")


def since(runs: list[Run], number: int) -> list[Run]:
    """Give the runs from the one that is this many back.

    Only runs that updated more than dependencies count towards the number, but
    the others in between and after them are included.
    """
    for index in range(len(runs) - 1, -1, -1):
        if runs[index].visible():
            number -= 1
            if number == 0:
                return runs[index:]
    return runs


def latest(runs: list[Run]) -> Run | None:
    """Give the last run that updated more than dependencies."""
    return next((run for run in reversed(runs) if run.visible()), None)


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
