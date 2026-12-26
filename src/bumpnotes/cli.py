"""The bumpnotes command."""

import argparse
import sys
from collections import Counter

from bumpnotes import history
from bumpnotes.installed import read_installed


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
    arguments = parser.parse_args()
    try:
        return arguments.run()
    except (OSError, history.HistoryError) as error:
        _warn(str(error))
        return 1


def _warn(message: str) -> None:
    print(f"bumpnotes: {message}", file=sys.stderr)


def _record() -> int:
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
        counts = (
            f"{count} {kind}{'s' if count > 1 else ''}"
            for kind, count in kinds.most_common()
        )
        print(f"Recorded {', '.join(counts)}.")
    return 0
