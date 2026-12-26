"""The bumpnotes command."""

import argparse
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from bumpnotes import cache, display, history, sources, updates
from bumpnotes.installed import Item, read_installed
from bumpnotes.releases import Result
from bumpnotes.versions import without_revision

# How many repositories to ask for releases at once.
WORKERS = 8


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
    arguments = parser.parse_args()
    try:
        status = arguments.run(arguments)
        sys.stdout.flush()
        return status
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # Whatever read the output, such as head, has seen enough. Python would
        # complain when it flushes the rest at the end.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except (OSError, history.HistoryError, sources.SourcesError) as error:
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


def _fetch(arguments: argparse.Namespace) -> int:
    runs = updates.read_runs(history.state_directory())
    if arguments.numbers:
        numbered = {update.number: update for run in runs for update in run.updates}
        numbers = list(dict.fromkeys(arguments.numbers))
        if unknown := [str(number) for number in numbers if number not in numbered]:
            _warn(f"there is no update {', '.join(unknown)}")
            return 1
        chosen = [numbered[number] for number in numbers]
        blocks = []
    else:
        # The runs after the latest one with updates only have dependencies.
        run = next(iter(updates.latest(runs, 1)), None)
        chosen = [u for u in run.updates if not u.dependency] if run else []
        if not (run and chosen):
            print("No updates to fetch.")
            return 0
        blocks = [f"{run.time.astimezone():%Y-%m-%d %H:%M}"]

    own = sources.read_own()
    found = []
    for update in chosen:
        old, new = _plain(update)
        source = sources.find(own, update.name, update.item, new)
        if update.kind == "downgrade" or update.item.get("self_updating"):
            source.repository = None
        found.append((update, source, (source.repository, old, new)))
    # Several items can come from one release, such as the fonts of a project.
    keys = {key for _, source, key in found if source.repository}
    pool = ThreadPoolExecutor(WORKERS)
    try:
        fetched = pool.map(lambda key: cache.fetch(*key), keys)
        results = dict(zip(keys, fetched, strict=True))
    finally:
        # Do not go on with the rest after Ctrl-C.
        pool.shutdown(cancel_futures=True)

    status = 0
    for update, source, key in found:
        if source.repository:
            result = results[key]
        elif source.url:
            result = Result("link only")
        else:
            result = Result("not found", reason="no source")
        if result.status == "failed" or result.stale:
            status = 1
        blocks.append(_heading(update, source, result))
        for release in result.releases:
            text = release.text.strip() or "(no text)"
            blocks.append(f"── {_line(release.tag)}  {release.date}\n{text}")
    display.show("\n\n".join(blocks))
    return status


def _plain(update: updates.Update) -> tuple[str, str]:
    """Give both versions as the project itself writes them."""
    old, new = update.old["version"], update.new["version"]
    return without_revision(update.name, old), without_revision(update.name, new)


def _heading(update: updates.Update, source: sources.Source, result: Result) -> str:
    old, new = _versions(update)
    title = f"━━ {update.number}  {update.name}  {old} → {new}{_notes(update)}"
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


def _line(text: str) -> str:
    return " ".join(text.split())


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
