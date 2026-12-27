"""The bumpnotes command."""

import argparse
import os
import signal
import sys
from collections import Counter
from datetime import datetime
lazy from concurrent.futures import ThreadPoolExecutor

from bumpnotes import display, history, updates
from bumpnotes.installed import Item, read_installed

# Only fetch needs these, and the other commands start faster without them.
lazy from bumpnotes import cache, sources
lazy from bumpnotes.releases import Release, Result

# How many repositories to ask for releases at once.
WORKERS = 8


def main() -> int:
    # Let Ctrl-C end this at once. As an exception, it would only reach the main
    # thread, and the others would go on. What a shell runs in the background
    # keeps ignoring it.
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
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
    fetch = commands.add_parser(
        "fetch", help="fetch the release notes for the recorded updates"
    )
    fetch.add_argument(
        "numbers",
        nargs="*",
        type=_positive,
        metavar="NUMBER",
        help="an update, as numbered by list"
        " (default: the latest ones, without dependencies)",
    )
    fetch.set_defaults(run=_fetch)
    try:
        try:
            arguments = parser.parse_args()
            return arguments.run(arguments)
        finally:
            sys.stdout.flush()
    except BrokenPipeError:
        # Whatever read the output, such as head, has seen enough. Python would
        # complain when it flushes the rest at the end.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except (
        OSError,
        history.HistoryError,
        updates.UnknownNumberError,
        sources.SourcesError,
    ) as error:
        _warn(str(error))
        return 1


def _positive(text: str) -> int:
    if text.isdecimal() and (number := int(text)):
        return number
    raise argparse.ArgumentTypeError(f"{text!r} is not a positive number")


def _warn(message: str) -> None:
    print(f"bumpnotes: {display.clean(message)}", file=sys.stderr)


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
        record = history.next_record(last, reading)
        if record:
            history.save(directory, record)

    if reading.undetermined:
        _warn(
            f"could not read the version of {', '.join(sorted(reading.undetermined))}"
        )
    if record and last is None:
        print(f"Recorded {len(record['items'])} items to compare with next time.")
    elif not record or not record["changes"]:
        print("No changes.")
    else:
        kinds = Counter(change["kind"] for change in record["changes"])
        counts = (_count(count, kind) for kind, count in kinds.most_common())
        print(f"Recorded {', '.join(counts)}.")
    return 0


def _list(arguments: argparse.Namespace) -> int:
    runs = updates.read_runs(history.state_directory())
    blocks = []
    digits = width = 0
    for run in updates.since(runs, arguments.number):
        shown = run.updates if arguments.all else run.requested
        rows = []
        for update in shown:
            source, _, name = update.name.partition(":")
            rows.append((update.number, source, name, _change(update)))
            digits = max(digits, len(str(update.number)))
            width = max(width, len(name))
        counts = []
        if hidden := len(run.updates) - len(shown):
            counts.append(f"{_count(hidden, 'dependency change')} hidden")
        if run.revisions:
            counts.append(_count(run.revisions, "revision"))
        if rows or counts:
            blocks.append((run.time, rows, ", ".join(counts)))
    if not blocks:
        print("No updates recorded yet.")
        return 0

    for index, (time, rows, counts) in enumerate(blocks):
        if index:
            print()
        print(_minute(time))
        for number, source, name, change in rows:
            row = f"  {number:>{digits}}  {source:<7}  {name:<{width}}  {change}"
            print(display.clean(row))
        if counts:
            print(f"  {'':{digits}}  {counts}")
    return 0


def _fetch(arguments: argparse.Namespace) -> int:
    runs = updates.read_runs(history.state_directory())
    if arguments.numbers:
        chosen = updates.find(runs, arguments.numbers)
        blocks = []
    elif run := updates.latest(runs):
        chosen = run.requested
        blocks = [_minute(run.time)]
    else:
        print("No updates to fetch.")
        return 0

    own = sources.read_own()
    found = [(update, sources.find(own, update)) for update in chosen]
    # Several items can come from one release, such as the fonts of a project.
    results = _fetch_all({source.key for _, source in found if source.key})
    status = 0
    for update, source in found:
        if source.key:
            result = results[source.key]
        elif source.url:
            result = Result("link only")
        else:
            result = Result("not found", reason="no source")
        if result.status == "failed" or result.stale:
            status = 1
        blocks.append(_heading(update, source, result))
        blocks += (_notes(release) for release in result.releases)
    return display.show("\n\n".join(blocks)) or status


def _fetch_all(keys: set[sources.Key]) -> dict[sources.Key, Result]:
    with ThreadPoolExecutor(WORKERS) as pool:
        fetched = pool.map(lambda key: cache.fetch(*key), keys)
        return dict(zip(keys, fetched, strict=True))


def _heading(update: updates.Update, source: sources.Source, result: Result) -> str:
    title = f"━━ {update.number}  {update.name}  {_change(update)}"
    if result.releases:
        notes = ["partial"] if result.status == "partial" else []
        if result.stale:
            notes.append(f"cached {result.stale.astimezone():%Y-%m-%d}")
            notes.append(f"refresh failed: {result.reason}")
        outcome = _count(len(result.releases), "release")
        outcome += f" ({', '.join(notes)})" if notes else ""
    elif result.status == "failed":
        outcome = f"failed: {result.reason}"
    else:
        outcome = result.status + (f" ({result.reason})" if result.reason else "")
    url = result.releases[0].url if result.releases else source.url
    return f"{title}\n   {_line(outcome)}" + (f"  {_line(url)}" if url else "")


def _notes(release: Release) -> str:
    text = release.text.strip() or "(no text)"
    return f"── {_line(release.tag)}  {release.date}\n{text}"


def _line(text: str) -> str:
    return " ".join(text.split())


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'s' if count > 1 else ''}"


def _minute(time: datetime) -> str:
    return f"{time.astimezone():%Y-%m-%d %H:%M}"


def _change(update: updates.Update) -> str:
    """Give both versions, with the builds when only those tell them apart."""

    def text(item: Item) -> str:
        build = item["build"] if same else None
        return f"{item['version']} ({build})" if build else item["version"]

    same = update.old["version"] == update.new["version"]
    notes = []
    if update.kind == "downgrade":
        notes.append("downgrade")
    if update.dependency:
        notes.append("dependency")
    change = f"{text(update.old)} → {text(update.new)}"
    return change + (f"  ({', '.join(notes)})" if notes else "")
