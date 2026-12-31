"""What the tests of the commands share."""

import contextlib
import json
import os
import pty
import resource
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

from bumpnotes import checked, history, updates
from bumpnotes.installed import Item, Reading

COMMAND = (sys.executable, "-m", "bumpnotes")

GH = """
import json, os, signal, sys, time
from pathlib import Path

temp = Path({temp!r})
if "--hostname=github.com" not in sys.argv:
    sys.exit("no host")
if sys.argv[1] != "api":
    sys.exit("no request")
def log(line):
    with (temp / "calls").open("a") as calls:
        calls.write(f"{{line}}\\n")
if sys.argv[3].startswith("repos/"):
    log(sys.argv[3])
    if sys.argv[4:] != ["--header=Accept: application/vnd.github.raw"]:
        sys.exit("no raw file")
    text = json.loads((temp / "changelogs.json").read_text()).get(sys.argv[3])
    if text is None:
        sys.exit("gh: Not Found (HTTP 404)")
    sys.stdout.buffer.write(text.encode())
    sys.exit()
fields = dict(word.split("=", 1) for word in sys.argv if "=" in word)
repository = fields["owner"] + "/" + fields["name"]
number = int(fields.get("after", 0))
pages = json.loads((temp / "pages.json").read_text())[repository]
# After reading the pages, so that a test can now change them.
log(f"{{repository}} {{number}}")
while (temp / "hold").exists():
    time.sleep(0.01)
if pages[number] == "interrupt":
    os.kill(os.getppid(), signal.SIGINT)
    time.sleep(0.5)
    pages[number] = []
if isinstance(pages[number], str):
    sys.exit(pages[number])
page = {{
    "pageInfo": {{"hasNextPage": number + 1 < len(pages), "endCursor": str(number + 1)}},
    "nodes": pages[number],
}}
print(json.dumps({{"data": {{"repository": {{"releases": page}}}}}}))
"""


def release(tag, text="", *, draft=False, prerelease=False):
    return {
        "tagName": tag,
        "isDraft": draft,
        "isPrerelease": prerelease,
        "publishedAt": None if draft else "2026-01-02T23:00:00Z",
        "url": f"https://github.example/{tag}",
        "description": text,
    }


class CommandTest(unittest.TestCase):
    """Run bumpnotes with directories and commands of its own."""

    def setUp(self):
        # What a shell runs in the background starts with this ignored.
        handler = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, handler)
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.temp / "bin"
        self.bin.mkdir()
        self.home = self.temp / "home"
        self.home.mkdir()
        self.state = self.temp / "state" / "bumpnotes"
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.bin),
            "XDG_STATE_HOME": str(self.temp / "state"),
        }

    def command(self, name, script):
        """Put a command on PATH."""
        path = self.bin / name
        # It can be a link to the real one.
        path.unlink(missing_ok=True)
        path.write_text(script)
        path.chmod(0o755)

    def shell_command(self, name, script):
        """Put a command that is written for sh on PATH."""
        self.command(name, f"#!/bin/sh\n{script}\n")

    def shell_path(self, name):
        """Give the path of a file in the temporary directory, for a script."""
        return shlex.quote(str(self.temp / name))

    def python_command(self, name, script, **values):
        """Put a command that is written in Python on PATH."""
        path = self.temp / f"{name}.py"
        path.write_text(script.format(temp=str(self.temp), **values))
        # The path of Python can be too long for a "#!" line, or have a space.
        words = shlex.join([sys.executable, "-I", str(path)])
        self.shell_command(name, f'exec {words} "$@"')

    def bumpnotes(
        self,
        *arguments,
        status=0,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **options,
    ):
        result = subprocess.run(
            [*COMMAND, *map(str, arguments)],
            env=self.env,
            stdout=stdout,
            stderr=stderr,
            encoding="utf-8",
            **options,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def unread_pipe(self):
        """Give the end to write to of a pipe that nobody reads any more."""
        reader, writer = os.pipe()
        os.close(reader)
        self.addCleanup(os.close, writer)
        return writer

    def fill_output(self, room, *arguments, **options):
        """Run with an output that is full after this many bytes.

        Give the result, and what was written.
        """
        # What bumpnotes stores has to fit as well.
        limit = 1 << 20
        path = self.temp / "output"
        path.write_bytes(b" " * (limit - room))
        with path.open("a") as file:
            result = self.bumpnotes(
                *arguments,
                stdout=file,
                preexec_fn=lambda: resource.setrlimit(
                    resource.RLIMIT_FSIZE, (limit, limit)
                ),
                **options,
            )
        return result, path.read_text(errors="replace").lstrip(" ")

    @contextlib.contextmanager
    def hold(self):
        """Have the commands wait that look for this file, until it is deleted."""
        path = self.temp / "hold"
        path.touch()
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)

    def wait(self, done, seconds=10):
        end = time.monotonic() + seconds
        while not done():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)

    def files(self):
        """Give the files of the records, oldest first."""
        return sorted(self.state.glob("*.json"))


class HistoryTest(CommandTest):
    """Run bumpnotes on a made-up history, with one record a day."""

    def setUp(self):
        super().setUp()
        self.env["TZ"] = "XST-9"
        self.last: history.Record | None = None
        self.time = datetime(2026, 1, 1, 20, 0, tzinfo=UTC)

    def save(self, items: dict[str, Item]):
        """Record that these are installed, on the next day."""
        record = history.next_record(self.last, Reading(items=items))
        assert record
        self.last = record | {"time": self.time.isoformat()}
        self.time += timedelta(days=1)
        self.state.mkdir(parents=True, exist_ok=True)
        history.save(self.state, self.last)


class ReleasesTest(HistoryTest):
    """Run bumpnotes against a gh command with made-up releases."""

    def setUp(self):
        super().setUp()
        self.python_command("gh", GH)
        self.env["XDG_CACHE_HOME"] = str(self.temp / "cache")
        self.env["XDG_CONFIG_HOME"] = str(self.temp / "config")
        self.items = {}
        self.pages = {}
        self.changelogs = {}

    def install(self, name, version, **item):
        """Have this installed in the next record."""
        before = self.items.get(name, {"repository": "example/tool", "build": None})
        self.items[name] = before | item | {"version": version}

    def record(self):
        self.save(self.items)

    def update(self, name, old, new, **item):
        self.install(name, old, **item)
        self.record()
        self.install(name, new)
        self.record()

    def publish(self, *pages, repository="example/tool"):
        self.pages[repository] = pages
        (self.temp / "pages.json").write_text(json.dumps(self.pages))

    def publish_changelog(
        self, text, file="CHANGELOG.md?ref=main", *, repository="example/tool"
    ):
        """Have a file with this text, or none, and give the call that asks for it."""
        call = f"repos/{repository}/contents/{file}"
        self.changelogs[call] = text
        (self.temp / "changelogs.json").write_text(json.dumps(self.changelogs))
        return call

    def set_sources(self, sources):
        """Set the user's own sources."""
        path = self.temp / "config" / "bumpnotes" / "sources.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        # In TOML, there are no halves of surrogate pairs.
        lines = [
            " = ".join(json.dumps(text, ensure_ascii=False) for text in source)
            for source in sources.items()
        ]
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def pick(self):
        """Have the commands run as in the picker."""
        position = updates.position(updates.read_runs(self.state))
        self.env["BUMPNOTES_IN_PICKER"] = position

    def publish_notes(self):
        """Have an update with notes, as the first one."""
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "Notes"), release("1")])

    def calls(self):
        """Give the pages that were asked for since the last time."""
        return self.take_lines("calls")

    def take_lines(self, name):
        path = self.temp / name
        lines = path.read_text().splitlines() if path.exists() else []
        path.unlink(missing_ok=True)
        return lines

    def fetch(self, *numbers, **options):
        return self.bumpnotes("fetch", *numbers, **options)

    def fetch_on_terminal(self, status=0):
        terminal, output = pty.openpty()
        self.addCleanup(os.close, terminal)
        try:
            self.fetch(1, status=status, stdout=output)
            # One reading can give only a part.
            os.write(output, b"<end>")
            shown = b""
            while not shown.endswith(b"<end>"):
                shown += os.read(terminal, 65536)
            return shown.decode()
        finally:
            os.close(output)

    def outcomes(self, *numbers, status=0):
        """Give what is said about each update."""
        lines = self.fetch(*numbers, status=status).stdout.splitlines()
        return [
            outcome.strip()
            for heading, outcome in pairwise(lines)
            if heading.startswith("━━ ")
        ]

    def outcome(self, status=0):
        """Give what is said about the first update."""
        (outcome,) = self.outcomes(1, status=status)
        return outcome

    def cache_directory(self):
        return Path(self.env["XDG_CACHE_HOME"]) / "bumpnotes" / "releases"

    def cache_files(self):
        return self.cache_directory().glob("*.json")

    def clear_cache(self):
        """Delete the notes. The locks can be in use."""
        for path in self.cache_files():
            path.unlink()

    def cache_entry(self):
        """Give the only file in the cache, and what it holds."""
        (path,) = self.cache_files()
        return path, checked.load(path.read_bytes())

    def age_cache(self, **age):
        path, entry = self.cache_entry()
        time = datetime.fromisoformat(entry["time"]) - timedelta(**age)
        path.write_bytes(checked.dump(entry | {"time": time.isoformat()}))
        return time


class OpenedTest(ReleasesTest):
    """Keep what would be opened."""

    def setUp(self):
        super().setUp()
        # A line for each argument.
        self.shell_command(
            "open", f"printf '%s\\n' \"$@\" >> {self.shell_path('opened')}"
        )

    def opened(self):
        """Give what was opened since the last time."""
        return self.take_lines("opened")
