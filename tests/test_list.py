"""Run bumpnotes list on a made-up history."""

import os
import unittest

from support import HistoryTest

from bumpnotes import history
from bumpnotes.installed import Reading


def formula(version, *, dependency=False):
    return {"version": version, "dependency": dependency}


def library(version):
    return formula(version, dependency=True)


def app(version, build=None):
    return {"version": version, "build": build, "self_updating": build is not None}


class ListTest(HistoryTest):
    def install(self, **items):
        """Record these on the next day, together with what was there before."""
        names = {name.replace("_", ":", 1): item for name, item in items.items()}
        before = self.last["items"] if self.last else {}
        self.save({name: item for name, item in (before | names).items() if item})

    def run_list(self, *arguments):
        return self.bumpnotes("list", *arguments).stdout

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
        common = [
            "2026-01-03 05:00",
            "  1  cask     app    1.2 (7) → 1.2 (8)",
            "  2  cask     other  3.0 → 3.1",
            "  3  formula  down   2.0 → 1.0  (downgrade)",
        ]
        self.assert_list(
            [
                *common,
                "  6  formula  tool   1.0 → 1.1",
                "     2 dependency changes hidden (liba, libb), 2 revisions (libc, revised)",
            ]
        )
        self.assert_list(
            [
                *common,
                "  4  formula  liba   1.0 → 1.1  (dependency)",
                "  5  formula  libb   2.0 → 1.0  (downgrade, dependency)",
                "  6  formula  tool   1.0 → 1.1",
                "     2 revisions (libc, revised)",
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
                "     1 dependency change hidden (lib)",
                "",
                "2026-01-07 05:00",
                "  4  formula  tool  3 → 4",
                "",
                "2026-01-08 05:00",
                "     1 dependency change hidden (lib)",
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
        default = self.run_list()
        self.assertEqual(default, self.run_list("-n5"))
        self.assertNotEqual(default, self.run_list("-n6"))

    def test_shows_a_history_of_only_dependencies(self):
        self.install(formula_lib=library("1"))
        self.install(formula_lib=library("2"))
        self.assert_list(["2026-01-03 05:00", "    1 dependency change hidden (lib)"])

    def test_names_only_some_of_what_it_counts(self):
        def install(libraries, library_version, tools, tool_version):
            items = {
                f"formula_lib@{number}": library(library_version)
                for number in range(libraries)
            } | {
                f"formula_tool@{number}": formula(tool_version)
                for number in range(tools)
            }
            self.install(**items)

        install(7, "1", 6, "1")
        install(5, "2", 1, "1_1")
        install(7, "3", 6, "1_2")
        revisions = "6 revisions (tool@0, tool@1, tool@2, tool@3, tool@4, and 1 more)"
        self.assert_list(
            [
                "2026-01-03 05:00",
                "    5 dependency changes hidden (lib@0, lib@1, lib@2, lib@3, lib@4),"
                " 1 revision (tool@0)",
                "",
                "2026-01-04 05:00",
                "    7 dependency changes hidden"
                " (lib@0, lib@1, lib@2, lib@3, lib@4, and 2 more), " + revisions,
            ]
        )
        last = self.run_list("--all").splitlines()[-1]
        self.assertEqual(last.strip(), revisions)

    def test_goes_by_what_was_a_dependency_at_the_time(self):
        self.install(formula_a=library("1"), formula_b=formula("1"))
        self.install(formula_a=library("2"), formula_b=formula("2"))
        self.install(formula_a=formula("3"), formula_b=library("3"))
        self.assert_list(
            [
                "2026-01-03 05:00",
                "  2  formula  b  1 → 2",
                "     1 dependency change hidden (a)",
                "",
                "2026-01-04 05:00",
                "  3  formula  a  2 → 3",
                "     1 dependency change hidden (b)",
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

    def test_removes_what_controls_the_terminal(self):
        self.install(cask_app=app("1"))
        self.install(cask_app=app("2\x1b[31m\u202e"))
        self.assert_list(["2026-01-03 05:00", "  1  cask     app  1 → 2"])

    def test_removes_what_controls_the_terminal_from_names(self):
        names = {"lib": "formula_lib\x1b[31m\u202e", "tool": "formula_tool\x1b[0m\n"}
        self.install(**{names["lib"]: library("1"), names["tool"]: formula("1")})
        self.install(**{names["lib"]: library("2"), names["tool"]: formula("1_1")})
        self.assert_list(
            [
                "2026-01-03 05:00",
                "    1 dependency change hidden (lib), 1 revision (tool)",
            ]
        )

    def test_stops_at_an_old_record_it_cannot_read(self):
        # Leaving it out would shift the numbers of everything after it.
        for version in range(1, 5):
            self.install(formula_tool=formula(str(version)))
        path = self.files()[1]
        path.write_text(path.read_text().replace("upgrade", "removal"))
        result = self.bumpnotes("list", "-n1", status=1)
        self.assertIn(f"{path} is damaged", result.stderr)

    def test_shows_a_time_that_is_out_of_range_here(self):
        self.install(formula_tool=formula("1"))
        self.install(formula_tool=formula("2"))
        record = history.next_record(
            self.last, Reading(items={"formula:tool": formula("3")})
        )
        assert record
        # In the time zone of the tests, this is in the year 10000.
        history.save(self.state, record | {"time": "9999-12-31T20:00:00+00:00"})
        listed = self.run_list()
        self.assertIn("  1  formula  tool  1 → 2\n", listed)
        self.assertTrue(
            listed.endswith("\n9999-12-31 20:00\n  2  formula  tool  2 → 3\n")
        )

    def test_shows_what_the_output_can_hold(self):
        self.install(formula_tool=formula("1"))
        self.install(formula_tool=formula("2"))
        self.env["PYTHONIOENCODING"] = "ascii"
        self.assertIn("  tool  1 ? 2\n", self.run_list())

    def test_works_where_no_character_can_be_replaced(self):
        # This encoding only knows how to fail.
        self.env["PYTHONIOENCODING"] = "idna"
        self.assertIn("No updates recorded yet.", self.run_list())

    def test_says_once_that_the_output_is_full(self):
        self.install(formula_tool=formula("1"))
        self.install(formula_tool=formula("2"))
        result, _ = self.fill_output(0, "list", status=1)
        self.assertRegex(
            result.stderr, r"\Abumpnotes: \[Errno \d+\] File too large\n\Z"
        )

    def test_works_without_an_output(self):
        self.install(formula_tool=formula("1.0"))
        self.install(formula_tool=formula("1.1"))
        for argument in ("list", "fetch", "--help"):
            with self.subTest(argument=argument):
                result = self.bumpnotes(
                    argument, stdout=None, preexec_fn=lambda: os.close(1)
                )
                self.assertEqual(result.stderr, "")

    def test_refuses_a_number_that_is_not_positive(self):
        for number in ("0", "-1", "x"):
            with self.subTest(number=number):
                result = self.bumpnotes("list", "-n", number, status=2)
                self.assertIn("is not a positive number", result.stderr)


if __name__ == "__main__":
    unittest.main()
