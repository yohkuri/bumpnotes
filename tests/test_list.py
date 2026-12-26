"""Run bumpnotes list on a made-up history."""

import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bumpnotes import history
from bumpnotes.installed import Reading


def formula(version, *, dependency=False):
    return {"version": version, "dependency": dependency}


def library(version):
    return formula(version, dependency=True)


def app(version, build=None):
    return {"version": version, "build": build, "self_updating": build is not None}


class ListTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "bumpnotes"
        self.env = {**os.environ, "XDG_STATE_HOME": temp.name, "TZ": "XST-9"}
        self.last: history.Record | None = None
        self.time = datetime(2026, 1, 1, 20, 0, tzinfo=UTC)

    def install(self, **items):
        """Record these on the next day, together with what was there before."""
        names = {name.replace("_", ":", 1): item for name, item in items.items()}
        before = self.last["items"] if self.last else {}
        installed = {name: item for name, item in (before | names).items() if item}
        record = history.next_record(self.last, Reading(items=installed))
        assert record
        self.last = record | {"time": self.time.isoformat()}
        self.time += timedelta(days=1)
        self.state.mkdir(exist_ok=True)
        history.save(self.state, self.last)

    def run_list(self, *arguments, status=0):
        result = subprocess.run(
            [sys.executable, "-m", "bumpnotes", "list", *arguments],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result.stderr if status else result.stdout

    def assert_list(self, expected, *arguments):
        self.assertEqual(self.run_list(*arguments).splitlines(), expected)

    def test_shows_updates_and_counts_the_rest(self):
        self.install(
            formula_tool=formula("1.0"),
            formula_down=formula("2.0"),
            formula_revised=formula("1.0"),
            formula_gone=formula("1.0"),
            formula_liba=library("1.0"),
            formula_libb=library("2.0"),
            formula_libc=library("1.0"),
            cask_app=app("1.2", "7"),
            cask_other=app("3.0", "8"),
        )
        self.install(
            formula_tool=formula("1.1"),
            formula_down=formula("1.0"),
            formula_revised=formula("1.0_1"),
            formula_gone=None,
            formula_new=formula("1.0"),
            formula_liba=library("1.1"),
            formula_libb=library("1.0"),
            formula_libc=library("1.0_1"),
            cask_app=app("1.2", "8"),
            cask_other=app("3.1", "9"),
        )
        self.assert_list(
            [
                "2026-01-03 05:00",
                "  1  cask     app    1.2 (7) → 1.2 (8)",
                "  2  cask     other  3.0 → 3.1",
                "  3  formula  down   2.0 → 1.0  (downgrade)",
                "  6  formula  tool   1.0 → 1.1",
                "     2 dependency changes hidden, 2 revisions",
            ]
        )
        self.assert_list(
            [
                "2026-01-03 05:00",
                "  1  cask     app    1.2 (7) → 1.2 (8)",
                "  2  cask     other  3.0 → 3.1",
                "  3  formula  down   2.0 → 1.0  (downgrade)",
                "  4  formula  liba   1.0 → 1.1  (dependency)",
                "  5  formula  libb   2.0 → 1.0  (downgrade, dependency)",
                "  6  formula  tool   1.0 → 1.1",
                "     2 revisions",
            ],
            "--all",
        )

    def test_goes_back_a_number_of_runs_with_updates(self):
        self.install(formula_tool=formula("1"), formula_lib=library("1"))
        self.install(formula_tool=formula("2"))
        self.install(formula_tool=formula("3"))
        self.install(formula_lib=library("2"))
        self.install(formula_other=formula("1"))
        self.install(formula_tool=formula("4"))
        self.install(formula_lib=library("3"))
        self.assert_list(
            [
                "2026-01-04 05:00",
                "  2  formula  tool  2 → 3",
                "",
                "2026-01-05 05:00",
                "     1 dependency change hidden",
                "",
                "2026-01-07 05:00",
                "  4  formula  tool  3 → 4",
                "",
                "2026-01-08 05:00",
                "     1 dependency change hidden",
            ],
            "-n2",
        )
        # Showing the dependencies does not move the start.
        numbers = [
            line.split()[0]
            for line in self.run_list("-n2", "--all").splitlines()
            if line.startswith(" ")
        ]
        self.assertEqual(numbers, ["2", "3", "4", "5"])
        self.assertIn("  1  formula  tool", self.run_list("-n4"))

    def test_shows_five_runs_by_default(self):
        for version in range(1, 8):
            self.install(formula_tool=formula(str(version)))
        self.assertEqual(self.run_list(), self.run_list("-n5"))
        self.assertNotEqual(self.run_list(), self.run_list("-n6"))

    def test_shows_a_history_of_only_dependencies(self):
        self.install(formula_lib=library("1"))
        self.install(formula_lib=library("2"))
        self.assert_list(["2026-01-03 05:00", "    1 dependency change hidden"])

    def test_goes_by_what_was_a_dependency_at_the_time(self):
        self.install(formula_a=library("1"), formula_b=formula("1"))
        self.install(formula_a=library("2"), formula_b=formula("2"))
        self.install(formula_a=formula("3"), formula_b=library("3"))
        self.assert_list(
            [
                "2026-01-03 05:00",
                "  2  formula  b  1 → 2",
                "     1 dependency change hidden",
                "",
                "2026-01-04 05:00",
                "  3  formula  a  2 → 3",
                "     1 dependency change hidden",
            ]
        )

    def test_shows_a_formula_that_may_be_a_dependency(self):
        self.install(formula_tool={"version": "1"})
        self.install(formula_tool={"version": "2"})
        self.assertIn("formula  tool  1 → 2", self.run_list())

    def test_says_so_when_there_is_nothing_to_list(self):
        self.assert_list(["No updates recorded yet."])
        self.assertFalse(self.state.exists())
        self.install(formula_tool=formula("1"))
        self.assert_list(["No updates recorded yet."])
        self.install(formula_new=formula("1"))
        self.assert_list(["No updates recorded yet."])

    def test_stops_at_an_old_record_it_cannot_read(self):
        # Leaving it out would shift the numbers of everything after it.
        for version in range(1, 5):
            self.install(formula_tool=formula(str(version)))
        path = sorted(self.state.glob("*.json"))[1]
        path.write_text("{")
        self.assertIn(str(path), self.run_list("-n1", status=1))

    def test_refuses_a_number_that_is_not_positive(self):
        for number in ("0", "-1", "x"):
            with self.subTest(number=number):
                error = self.run_list("-n", number, status=2)
                self.assertIn("is not a positive number", error)


if __name__ == "__main__":
    unittest.main()
