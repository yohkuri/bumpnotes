"""The bumpnotes command."""

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import suppress
from datetime import datetime
from io import TextIOWrapper
from pathlib import Path
lazy from concurrent.futures import ThreadPoolExecutor

from bumpnotes import commands, display, history, updates
from bumpnotes.installed import Item, read_installed

# Not every command needs these, and the others start faster without them.
lazy from bumpnotes import cache, picker, sources
lazy from bumpnotes.releases import Release, Result

# How many repositories to ask for releases at once.
WORKERS = 8
# The picker waits for it.
OPEN_TIMEOUT = 10
NAME_LIMIT = 60
# How many of the items that are only counted to name, so that a large update does
# not fill the terminal with them.
NAMED = 5

_BLANK_START = re.compile(r"\A(?:[ \t]*\n)+")


def main() -> int:
    # Let Ctrl-C end this at once. As an exception, it would only reach the main
    # thread, and the others would go on. What a shell runs in the background
    # keeps ignoring it.
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    if sys.stdout is None:
        # It was closed. print() would drop the output, but not everything else can.
        sys.stdout = open(os.devnull, "w")
    if isinstance(sys.stdout, TextIOWrapper):
        # Not every output can hold an arrow, nor replace it.
        with suppress(UnicodeError):
            "".encode(sys.stdout.encoding, "replace")
            sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(
        prog="bumpnotes",
        description="Read what changed in the software an update just upgraded.",
    )
    subparsers = parser.add_subparsers(required=True, metavar="COMMAND")
    record = subparsers.add_parser(
        "record", help="record the installed versions and what changed"
    )
    record.set_defaults(run=_record)
    list_ = subparsers.add_parser("list", help="list the recorded updates")
    list_.add_argument(
        "-n",
        dest="number",
        type=_positive,
        default=5,
        metavar="NUMBER",
        help="how many runs with updates to go back (default: %(default)s)",
    )
    list_.set_defaults(run=_list)
    fetch = subparsers.add_parser(
        "fetch", help="fetch the release notes for the recorded updates"
    )
    fetch.set_defaults(run=_fetch)
    open_ = subparsers.add_parser(
        "open", help="open the release notes in the browser, without fetching them"
    )
    open_.set_defaults(run=_open)
    browse = subparsers.add_parser(
        "browse", help="pick an update, and read its release notes"
    )
    browse.set_defaults(run=_browse)
    for subcommand in (list_, browse):
        subcommand.add_argument(
            "--all",
            action="store_true",
            help="also show formulae that are installed only as dependencies",
        )
    for subcommand, nargs, default in (
        (fetch, "*", " (default: the latest ones, without dependencies)"),
        (open_, "+", ""),
    ):
        subcommand.add_argument(
            "numbers",
            nargs=nargs,
            type=_positive,
            metavar="NUMBER",
            help="an update, as numbered by list" + default,
        )
    try:
        try:
            arguments = parser.parse_args()
            return arguments.run(arguments)
        finally:
            try:
                sys.stdout.flush()
            except OSError:
                _discard_output()
                raise
    except BrokenPipeError:
        # Whatever read the output, such as head, has seen enough.
        return 1
    except (
        OSError,
        history.HistoryError,
        updates.ChangedHistoryError,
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
        # If this cannot be written, that is still an error.
        print(f"Recorded {', '.join(counts)}.", flush=True)
        if kinds.keys() & updates.LISTED:
            _show_recorded(directory, record["time"])
    return 0


def _show_recorded(directory: Path, time: str) -> None:
    """Show the updates of the record with this time, as list does.

    The record is written, so nothing here may make the command fail.
    """
    try:
        # Not just the last one: another run can have followed.
        run = updates.read_run(directory, datetime.fromisoformat(time))
        lines = _lines([run])
        # The first one has the time, which is now.
        next(lines)
    except Exception as error:
        known = isinstance(error, (OSError, history.HistoryError))
        reason = display.clean(str(error) if known else repr(error))
        lines = [f"The updates cannot be shown: {reason}"]
    try:
        for line in lines:
            print(line)
        sys.stdout.flush()
    except OSError:
        _discard_output()


def _discard_output() -> None:
    """Drop what could not be written. Python would try it again at the end."""
    with open(os.devnull, "wb") as nothing:
        os.dup2(nothing.fileno(), sys.stdout.fileno())


def _list(arguments: argparse.Namespace) -> int:
    runs = updates.read_runs(history.state_directory())
    lines = _lines(updates.since(runs, arguments.number), dependencies=arguments.all)
    print(next(lines, "No updates recorded yet."))
    for line in lines:
        print(line)
    return 0


def _lines(runs: list[updates.Run], *, dependencies: bool = False) -> Iterator[str]:
    """Lay out the updates of the runs, and count the rest. Skip runs without any."""
    blocks = []
    digits = width = 0
    for run in runs:
        rows = []
        for update in run.visible(dependencies=dependencies):
            source, _, name = display.one_line(update.name).partition(":")
            rows.append((update.number, source, name, _change(update)))
            digits = max(digits, len(str(update.number)))
            width = max(width, len(name))
        counts = []
        hidden = [update.name for update in run.updates if update.dependency]
        if hidden and not dependencies:
            count = _count(len(hidden), "dependency change")
            counts.append(f"{count} hidden ({_names(hidden)})")
        if run.revisions:
            count = _count(len(run.revisions), "revision")
            counts.append(f"{count} ({_names(run.revisions)})")
        if rows or counts:
            blocks.append((run.time, rows, ", ".join(counts)))

    for index, (time, rows, counts) in enumerate(blocks):
        if index:
            yield ""
        yield _minute(time)
        for number, source, name, change in rows:
            yield f"  {number:>{digits}}  {source:<7}  {name:<{width}}  {change}"
        if counts:
            yield f"  {'':{digits}}  {counts}"


def _names(items: list[str]) -> str:
    """Name the first items, without their kind, and count the rest."""
    names = [display.one_line(item).partition(":")[2] for item in items[:NAMED]]
    if (more := len(items) - NAMED) > 0:
        names.append(f"and {more} more")
    return ", ".join(names)


def _numbered_runs() -> list[updates.Run]:
    """Give the runs, unless the numbers in the picker are for others."""
    runs = updates.read_runs(history.state_directory())
    if position := picker.current_position():
        updates.check_position(runs, position)
    return runs


def _fetch(arguments: argparse.Namespace) -> int:
    runs = _numbered_runs()
    if arguments.numbers:
        chosen = updates.find(runs, arguments.numbers)
        blocks = []
    elif run := updates.latest(runs):
        chosen = run.visible()
        blocks = [(_minute(run.time), "")]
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
        blocks.append((_heading(update, source, result), ""))
        blocks += (_notes(release) for release in result.releases)
    return display.show(blocks) or status


def _fetch_all(keys: set[sources.Key]) -> dict[sources.Key, Result]:
    if len(keys) <= 1:
        return {key: cache.fetch(key) for key in keys}
    with ThreadPoolExecutor(WORKERS) as pool:
        fetched = pool.map(cache.fetch, keys)
        return dict(zip(keys, fetched, strict=True))


def _open(arguments: argparse.Namespace) -> int:
    runs = _numbered_runs()
    own = sources.read_own()
    # Several updates can have the same page.
    pages: dict[str, list[str]] = {}
    status = 0
    for update in updates.find(runs, arguments.numbers):
        source = sources.find(own, update)
        name = display.one_line(update.name)
        url = _url(source, cache.peek(source.key) if source.key else None)
        if url:
            pages.setdefault(url, []).append(name)
        else:
            _warn(f"there is no link for {name}")
            status = 1
    # One at a time, to know which one failed.
    remaining = iter(pages.items())
    for url, names in remaining:
        try:
            failure = _open_page(url)
        except subprocess.TimeoutExpired:
            # The others would only take as long again.
            names += (name for _, more in remaining for name in more)
            failure = 1, commands.timeout_message("open", OPEN_TIMEOUT)
        if failure:
            status, reason = failure
            # The picker has little space, and some for the reason has to be left.
            name = ", ".join(names)
            if picker.current_position():
                # A character takes no more columns than it has bytes.
                name = name.encode()[:NAME_LIMIT].decode(errors="ignore")
            _warn(f"could not open {name}: {reason}")
    return status


def _open_page(url: str) -> tuple[int, str] | None:
    """Give the exit status and the reason if this fails."""
    try:
        opened = commands.run(["open", url], timeout=OPEN_TIMEOUT)
    except OSError as error:
        return 1, str(error)
    if opened.returncode == 0:
        return None
    reason = display.one_line(opened.stderr)
    return (
        commands.exit_status(opened.returncode),
        reason or commands.status_message("open", opened.returncode),
    )


def _browse(arguments: argparse.Namespace) -> int:
    runs = updates.read_runs(history.state_directory())
    chosen = []
    for run in runs:
        if shown := run.visible(dependencies=arguments.all):
            minute = _minute(run.time)
            chosen.extend(
                (minute, display.one_line(update.name), update) for update in shown
            )
    if not chosen:
        if any(run.updates for run in runs):
            print("Only dependencies were updated so far. Add --all to see them.")
        else:
            print("No updates recorded yet.")
        return 0
    if not shutil.which("fzf"):
        _warn("browse needs fzf. Without it, use list and fetch.")
        return 1

    width = max(len(name) for _, name, _ in chosen)
    # The latest is next to the prompt, as it is after list.
    return picker.browse(
        [
            f"{update.number}\t{minute}  {name:<{width}}  {_change(update)}"
            for minute, name, update in reversed(chosen)
        ],
        updates.position(runs),
    )


def _url(source: sources.Source, result: Result | None) -> str | None:
    """Give the release of the new version, or else the page that is known."""
    if result and result.releases and sources.is_link(result.releases[0].url):
        return result.releases[0].url
    return source.url


def _heading(update: updates.Update, source: sources.Source, result: Result) -> str:
    title = f"━━ {update.number}  {display.one_line(update.name)}  {_change(update)}"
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
    url = _url(source, result)
    return f"{title}\n   {display.one_line(outcome)}" + (f"  {url}" if url else "")


def _notes(release: Release) -> display.Block:
    # Spaces in front of the first line can make it code.
    text = _BLANK_START.sub("", re.sub(r"\r\n?", "\n", release.text)).rstrip("\n")
    if not display.clean(text).strip():
        text = "(no text)"
    heading = f"── {display.one_line(release.tag)}"
    return heading + (f"  {release.date}" if release.date else ""), text


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'s' if count > 1 else ''}"


def _minute(time: datetime) -> str:
    # At the end of the year 9999, only UTC can be in range.
    with suppress(OverflowError):
        time = time.astimezone()
    return f"{time:%Y-%m-%d %H:%M}"


def _change(update: updates.Update) -> str:
    """Give both versions, with the builds when only those tell them apart."""

    def text(item: Item) -> str:
        build = item["build"] if update.build_only else None
        version = item["version"]
        return display.one_line(f"{version} ({build})" if build else version)

    notes = []
    if update.kind == "downgrade":
        notes.append("downgrade")
    if update.dependency:
        notes.append("dependency")
    change = f"{text(update.old)} → {text(update.new)}"
    return change + (f"  ({', '.join(notes)})" if notes else "")
