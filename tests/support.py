"""What the tests of the commands share."""

import signal
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bumpnotes import history
from bumpnotes.installed import Item, Reading

COMMAND = (sys.executable, "-m", "bumpnotes")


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
        path.write_text(script)
        path.chmod(0o755)

    def bumpnotes(self, *arguments, status=0, stdout=subprocess.PIPE):
        result = subprocess.run(
            [*COMMAND, *map(str, arguments)],
            env=self.env,
            stdout=stdout,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result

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
