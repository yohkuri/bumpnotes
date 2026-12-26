"""The bumpnotes command."""

import argparse
import sys
from collections import Counter

from bumpnotes import history, updates
from bumpnotes.installed import Item, read_installed


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="bumpnotes",
        description="Read what changed in the software an update just upgraded.",
    )
    commands = parser.add_subparsers(required=True, metavar="COMMAND")
    record = commands.add_parser(
        "record", help="record the installed versions and what changed"
    )
    record.set_defaults(run=_record)
    list_ = commands.add_parser("list", help="list the recorded updates")
    list_.add_argument(
        "-n",
        dest="number",
        type=_positive,
        default=5,
        metavar="NUMBER",
        help="how many runs with updates to go back (default: %(default)s)",
    )
    list_.add_argument(
        "--all",
        action="store_true",
        help="also show formulae that are installed only as dependencies",
    )
    list_.set_defaults(run=_list)
    arguments = parser.parse_args()
    try:
        return arguments.run(arguments)
    except (OSError, history.HistoryError) as error:
        _warn(str(error))
        return 1


def _positive(text: str) -> int:
    if not (text.isdecimal() and int(text)):
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive number")
    return int(text)


def _warn(message: str) -> None:
    print(f"bumpnotes: {message}", file=sys.stderr)


def _record(_: argparse.Namespace) -> int:
    directory = history.state_directory()
    with history.locked(directory):
        last = history.load_last(directory)
        reading = read_installed()
        for warning in reading.warnings:
            _warn(warning)
        if not reading.items:
            _warn("no version could be read, so nothing was recorded")
            return 1
        if last is None and reading.warnings:
            # What is missing now would look newly installed the next time.
            _warn("the first record has to be complete, so nothing was recorded")
            return 1
        record = history.next_record(last, reading)
        if record:
            history.save(directory, record)

    if reading.undetermined:
        _warn(
            f"could not read the version of {', '.join(sorted(reading.undetermined))}"
        )
    if record is None:
        print("No changes.")
    elif last is None:
        print(f"Recorded {len(record['items'])} items to compare with next time.")
    else:
        kinds = Counter(change["kind"] for change in record["changes"])
        counts = (_count(count, kind) for kind, count in kinds.most_common())
        print(f"Recorded {', '.join(counts)}.")
    return 0


def _list(arguments: argparse.Namespace) -> int:
    runs = updates.read_runs(history.state_directory())
    blocks = []
    for run in updates.latest(runs, arguments.number):
        shown = [
            update for update in run.updates if arguments.all or not update.dependency
        ]
        counts = []
        if hidden := len(run.updates) - len(shown):
            counts.append(f"{_count(hidden, 'dependency change')} hidden")
        if run.revisions:
            counts.append(_count(run.revisions, "revision"))
        if shown or counts:
            blocks.append((run.time, shown, ", ".join(counts)))
    if not blocks:
        print("No updates recorded yet.")
        return 0

    listed = [update for _, shown, _ in blocks for update in shown]
    digits = max((len(str(update.number)) for update in listed), default=0)
    width = max((len(_split(update)[1]) for update in listed), default=0)
    for index, (time, shown, counts) in enumerate(blocks):
        if index:
            print()
        print(f"{time.astimezone():%Y-%m-%d %H:%M}")
        for update in shown:
            source, name = _split(update)
            old, new = _versions(update)
            print(
                f"  {update.number:>{digits}}  {source:<7}  {name:<{width}}"
                f"  {old} → {new}{_notes(update)}"
            )
        if counts:
            print(f"  {'':{digits}}  {counts}")
    return 0


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'s' if count > 1 else ''}"


def _split(update: updates.Update) -> tuple[str, str]:
    source, _, name = update.name.partition(":")
    return source, name


def _versions(update: updates.Update) -> tuple[str, str]:
    """Give both versions, with the builds when only those tell them apart."""

    def text(item: Item) -> str:
        build = item["build"] if same else None
        return f"{item['version']} ({build})" if build else item["version"]

    same = update.old["version"] == update.new["version"]
    return text(update.old), text(update.new)


def _notes(update: updates.Update) -> str:
    notes = []
    if update.kind == "downgrade":
        notes.append("downgrade")
    if update.dependency:
        notes.append("dependency")
    return f"  ({', '.join(notes)})" if notes else ""
