"""Read the notes from a changelog, on its own and with bumpnotes fetch."""

import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from support import OpenedTest

from bumpnotes import changelogs, releases

PAGE = "https://github.com/example/tool/blob/main/CHANGELOG.md"


def choose(text, old="1.0", new="1.2"):
    """Give the version, the date and the notes of what is chosen."""
    return changelogs.select(text, old, new)[0]


class SelectTest(unittest.TestCase):
    """Take what is after 1.0, up to and including 1.2."""

    def select(self, text, old="1.0", new="1.2"):
        chosen, complete = changelogs.select(text, old, new)
        return [(version, notes) for version, _, notes in chosen], complete

    def assert_partial(self, expected, *arguments, **options):
        self.assertEqual(self.select(*arguments, **options), (expected, False))

    def assert_complete(self, expected, *arguments, **options):
        self.assertEqual(self.select(*arguments, **options), (expected, True))

    def assert_nothing(self, *arguments, **options):
        self.assertEqual(choose(*arguments, **options), [])

    def test_does_not_mind_the_level_of_the_headings(self):
        text = (
            "# Log\n\n## 1.2.1\n\nc\n\n# 1.2.0\n\n### Fixes\n\nb\n\n"
            "## 1.1.9\na\n\n## 1.1.8\n"
        )
        self.assert_complete(
            [("1.2.1", "c"), ("1.2.0", "### Fixes\n\nb"), ("1.1.9", "a")],
            text,
            "1.1.8",
            "1.2.1",
        )

    def test_finds_the_version_in_each_kind_of_heading(self):
        for heading in (
            "## 1.2",
            "## v1.2",
            "## V1.2",
            "## [1.2]",
            "## [1.2](https://tool.example/1.1...1.2) (2026-01-02)",
            "## [v1.2] - 2026-01-02",
            "## **1.2**: a name",
            "## `1.2`",
            "## Version 1.2",
            "## 1.2 Jan 2, 2026",
            "## 1.2, a name",
            "## 1.2; a name",
            "## 1.2|a name",
            "## 1.2–a name",
            "## 1.2—a name",
            "## 1.2 prefers tabs",
            "## 1.2 a11y fixes",
            # The same words can stand for a prerelease.
            "## 1.2: Next steps",
            "## 1.2: Beta support",
            "## 1.2 (2026-01-02): Preview of colors",
            "## 1.2<!-- note -->",
            "## 1.2<br>2026-01-02",
            "## 1.2<BR/>2026-01-02",
            "## 1.2: adds a preview",
            "## 1.2 adds a preview",
            "## 1.2 and a half",
            "## 1.2, 0.9.1 (December 18, 2025)",
            "## 1.2 / 0.9.1",
            "## 1.2 - 2026.01.02",
            '## <a name="1.2"></a>1.2',
            "## ![new](https://tool.example/new.svg) 1.2",
            r"## 1\.2",
            # As it is shown, without what changes the direction of the text.
            "## &#x200e;1.2&#x200e;",
            "1.2\n===",
            "Version 1.2 (2026-01-02)\n------------------------",
            "\ufeff# 1.2",
        ):
            with self.subTest(heading=heading):
                # The "v" is left out, so that it does not come and go.
                self.assert_partial([("1.2", "Text")], f"{heading}\n\nText\n")

    def test_does_not_mind_what_comes_or_goes_around_a_version(self):
        for heading in (
            "# [1.1]",
            "# v1.1",
            "# V1.1",
            "# ![old](https://tool.example/old.svg) 1.1",
        ):
            with self.subTest(heading=heading):
                text = f"# 1.2\nb\n{heading}\na\n# 1.0\n"
                self.assert_complete([("1.2", "b"), ("1.1", "a")], text)

    def test_ends_before_the_old_version_however_it_is_written(self):
        self.assert_complete([("1.2", "A")], "# v1.2\nA\n# V1.0\nOLD\n# 0.9\nB\n")
        # Without a dot, it is not taken for a version, but not for a part either.
        text = "# 1.2\nA\n# 1\nOLD\n# 0.9\nC\n"
        self.assert_partial([("1.2", "A")], text, old="1")
        self.assert_partial([("1.2", "A")], "# 1.2\nA\n# Version 1.0\nOLD\n")

    def test_gives_the_date_of_the_heading(self):
        text = (
            "# 1.2 (2026-01-02)\n# 1.1 - 2026-01-01\n# 1.0.3\n2025-12-31\n"
            "# 1.0.2 12026-01-01\n# 1.0.1 2026-01-011\n"
        )
        chosen = choose(text)
        dates = [date for _, date, _ in chosen]
        self.assertEqual(dates, ["2026-01-02", "2026-01-01", "", "", ""])
        # One that is a part of the version is not when it was released.
        text = "# 1.2-2025-12-31 (2026-01-01)\n# 1.0\n"
        chosen = choose(text, new="1.2-2025-12-31")
        self.assertEqual(chosen, [("1.2-2025-12-31", "2026-01-01", "")])

    def test_keeps_other_headings_in_the_notes(self):
        notes = (
            "### Upgrading to 1.2\n\n### Fixes since 1.1\n\n### 3 fixes\n\n"
            "### 1.1 regressions\n\n### [1.1] regressions\n\n- a\n\n  # 1.1\n\n```\n# 1.1\n```\n\n- # 1.1\n\n> # 1.1\n\n"
            "- 1.1\n---\n\n1. 1.1\n===\n\n<!--\n# 1.1\n-->"
        )
        text = f"## Unreleased\n\nNew\n\n## 1.2\n\n{notes}\n\n## 1.1\n\nOld\n## 1.0\n"
        self.assert_complete([("1.2", notes), ("1.1", "Old")], text)

    def test_keeps_the_parts_beside_a_version(self):
        # Some projects do not put these below it.
        text = "## 1.2\n\n### Fixes\n\nb\n\n## New Contributors\n\nc\n\n## 1.0\n"
        notes = "### Fixes\n\nb\n\n## New Contributors\n\nc"
        self.assert_complete([("1.2", notes)], text)

    def test_takes_headings_that_go_on_when_they_are_not_below_a_version(self):
        text = "# 1.2 brings colors\nb\n# 1.1 is faster\na\n# 1.0 is out\n"
        self.assert_complete([("1.2", "b"), ("1.1", "a")], text)
        # Whatever there is further down.
        self.assert_complete([("1.2", "b"), ("1.1", "a")], f"{text}## 0.9\nz\n")

    def test_keeps_headings_that_go_on_below_a_version(self):
        for end in ("", "## 0.9\nz\n"):
            for first, heading, last in (
                ("1.2", "1.1: regressions", "1.0"),
                ("1.2 is out", "1.1: regressions", "1.0 is out"),
                ("1.2 is out", "1.1 is faster", "1.0 is out"),
            ):
                with self.subTest(end=end, heading=heading):
                    text = f"# {first}\nb\n## {heading}\nx\n# {last}\n{end}"
                    self.assert_complete([("1.2", f"b\n## {heading}\nx")], text)
        text = "# 1.3 is out\n### 1.2: regressions\nx\n# 1.1 is out\na\n# 1.0 is out\n"
        self.assert_nothing(text)

    def test_takes_patch_releases_that_go_on_below_their_version(self):
        for name in ("2.0", "2.0 series"):
            with self.subTest(name=name):
                text = f"# {name}\nc\n## 2.0.2: fix\nb\n## 2.0.1: start\na\n# 1.9\n"
                self.assert_complete([("2.0.2", "b")], text, "2.0.1", "2.0.2")
                expected = [("2.0.2", "b"), ("2.0.1", "a"), ("2.0", "c")]
                self.assert_complete(expected, text, "1.9", "2.0.2")
        # Not because the digits are the same.
        text = "# 1.1\nb\n## 1.10: plans\nx\n# 1.0\n"
        self.assert_complete([("1.1", "b\n## 1.10: plans\nx")], text, new="1.1")

    def test_leaves_out_the_versions_of_something_else(self):
        for text in (
            # Not even when the old version is there in the same way.
            "# 3.2\n#### Support Language 1.2 as well\n# 3.1\n"
            "#### Support Language 1.0 as well\n",
            "# 3.2\n### Language 1.2\nb\n# 3.1\n### Language 1.0\n",
            "# Version 3.2\n### Language 1.2\nb\n# Version 3.1\n### Language 1.0\n",
            "# Unreleased\n### Upgrade to 1.2\nb\n# 1.1\na\n# 0.9\n",
            "# Unreleased\n### Upgrade to 1.2\nb\n",
            # Nor below what is not released.
            "# Unreleased\n### Language 1.2\nb\n# 1.1\na\n# 1.0\n",
            "# 1.3 (unreleased)\n## Step 1.2\nb\n# 1.1\na\n# 1.0\n",
            "# 1.3 RC1\n## Step 1.2\nb\n# 1.1\na\n# 1.0\n",
        ):
            with self.subTest(text=text):
                self.assert_nothing(text)
        text = "# 1.2\nb\n### Language 1.2\nc\n# 1.0\n"
        self.assert_complete([("1.2", "b\n### Language 1.2\nc")], text)

    def test_refuses_to_choose_between_products(self):
        for text in (
            "# tool 1.2\n# library 1.2\n# tool 1.0\n",
            # Also when one of them has no name.
            "# Library 1.2\na\n# 1.2\nb\n# 1.0\n",
            # Whatever their levels are, and what is behind the version.
            "# Packages\n## tool 1.2\na\n# library 1.2\nb\n# tool 1.0\n",
            "# tool 1.2\na\n# library 1.2 (stable)\nb\n# tool 1.0\n",
            "# tool 1.2\na\n# library 1.2 is out\nb\n# tool 1.0\n",
            "## 1.2\nb\n## 1.0\n# Python 1.2 regressions\nx\n",
        ):
            with (
                self.subTest(text=text),
                self.assertRaises(releases.AmbiguousError),
            ):
                self.select(text)
        text = "# tool 1.2\nb\n# library 1.1\nx\n# tool 1.0\na\n"
        self.assert_partial([("1.2", "b")], text)

    def test_goes_by_the_headings_above(self):
        text = "# A 1.3\na\n## B 1.2\nx\n# B 1.2\nb\n## A 1.1\n# B 1.0\n"
        self.assert_complete([("1.2", "b\n## A 1.1")], text)
        # What is beside a version, but a part of it, does not hide it.
        notes = "b\n# Packages\n## Library 1.2\nx"
        self.assert_complete([("1.2", notes)], f"# 1.2\n{notes}\n# 1.0\n")
        # This one is not above them.
        text = "## 1.2\nb\n## 1.0\na\n# Library 3.0\nx\n"
        self.assert_complete([("1.2", "b")], text)

    def test_keeps_what_goes_on_after_a_version(self):
        for heading in (
            "1.1 regressions",
            "1.1: regressions",
            "1.1 (regressions)",
            "1.1 – migration",
            "[1.1]: regressions",
        ):
            # Something else can have the same level.
            for other in ("", "\n## Python 3.13\nc"):
                with self.subTest(heading=heading, other=other):
                    notes = f"b\n## {heading}\nx{other}"
                    text = f"# 1.2\n{notes}\n# 1.1\na\n"
                    self.assert_complete([("1.2", notes)], text, old="1.1")
        notes = "b\n## Python 3.10\nc"
        text = f"# 1.2 brings colors\n{notes}\n# 1.0 is out\na\n"
        self.assert_complete([("1.2", notes)], text)

    def test_ends_at_a_lower_heading_that_only_stands_for_versions(self):
        for heading in (
            "1",
            "v1",
            "1.x",
            "1.1.x",
            "1.1.*",
            "[1.1.x]",
            "1.1 RC1",
            "1.1 beta 2 (2026-01-01)",
            "1.1 (Jan 2nd, 2026) - RC1",
            "2026-01-01 1.1",
            "1.0 – 1.1",
            "Version 1",
            "Release 1",
            "2025-01-01 - 1.0 (stable)",
        ):
            with self.subTest(heading=heading):
                text = f"# 1.2\nb\n### {heading}\nx\n# 1.0\n"
                self.assert_partial([("1.2", "b")], text)
        for heading in ("Unreleased", "[Unreleased]", "1.3 (unreleased)"):
            with self.subTest(heading=heading):
                text = f"# 1.2\nb\n### {heading}\nx\n# 1.0\n"
                self.assert_complete([("1.2", "b")], text)
        for heading in (
            "3 fixes",
            "2FA",
            "64-bit",
            "Python 3.13",
            "Step 1",
            "Marked 2",
            "Unreleased fixes",
        ):
            with self.subTest(heading=heading):
                notes = f"b\n### {heading}\nx"
                self.assert_complete([("1.2", notes)], f"# 1.2\n{notes}\n# 1.0\n")

    def test_ends_at_a_lower_heading_with_the_same_name(self):
        for heading in ("Tool 1.1 RC1", "Tool 1.1.x", "Tool 1"):
            with self.subTest(heading=heading):
                text = f"# Tool 1.2\nb\n## {heading}\nx\n# Tool 1.0\n"
                self.assert_partial([("1.2", "b")], text)
        text = "# Tool 1.2\nb\n## Tool 1.1 (unreleased)\nx\n# Tool 1.0\n"
        self.assert_complete([("1.2", "b")], text)
        notes = "b\n## Library 1.1 RC1\nx"
        self.assert_complete([("1.2", notes)], f"# Tool 1.2\n{notes}\n# Tool 1.0\n")

    def test_reads_headings_as_markdown_has_them(self):
        for notes, heading in (
            ("b", "   # 1.0"),
            ("- ~~~\n  code\n  ~~~", "# 1.0"),
            ("> ```\n> code", "# 1.0"),
            ("[1.1]: https://tool.example\n---\n\nb", "# 1.0"),
            ("b\n\n    # 1.1", "# 1.0"),
            ("b\n\n[x]: https://tool.example\n1.0\n---", ""),
        ):
            with self.subTest(notes=notes, heading=heading):
                text = f"# 1.2\n{notes}\n\n{heading}\na\n"
                expected = notes.partition("\n\n[x]")[0]
                self.assert_complete([("1.2", expected)], text)

    def test_resolves_the_links_in_headings(self):
        links = "[tag]: https://tool.example\n[2025-01-01]: https://tool.example\n"
        text = f"# [1.2][tag] RC1\nx\n# 1.0\n\n{links}"
        self.assert_nothing(text)
        text = f"# [1.2][2025-01-01] - 2026-01-02\nb\n# 1.0\n\n{links}"
        chosen = choose(text)
        self.assertEqual(chosen, [("1.2", "2026-01-02", "b")])

    def test_does_not_mind_the_v_of_what_is_installed(self):
        for old, new in (("V1.0", "V1.2"), ("v1.0", "v1.2"), ("V1.0", "1.2")):
            with self.subTest(old=old, new=new):
                text = "# V1.2\nb\n# v1.0\na\n"
                self.assert_complete([("1.2", "b")], text, old, new)

    def test_gives_nothing_without_the_new_version(self):
        for heading in (
            "1.1",
            "1.2.1",
            "11.2",
            "1.2-rc1",
            "1.2 RC1",
            "1.2 (beta 2)",
            "1.2 - RC.1",
            "1.2.x",
            "1.2.*",
            "tool1.2",
            "Fix: 1.2",
            "Changes since 1.2",
            # Not supported, and the date is not the same for each version.
            "2026-05-01 v1.2",
            # What is shown is 1.2.1.
            "1.2&#x200e;.1",
            "1.2\x1b[0m.1",
            "1.2[3]",
            "1.2[.3]",
            "1.2<!--note-->.3",
            "1.2<span>.3</span>",
            "1.2<em>3</em>",
            # A prerelease, or not released.
            "1.2 b1",
            "1.2 b.1",
            "1.2: RC1",
            "1.2: RC1 is out",
            "1.2: Beta",
            "1.2 Beta support",
            "1.2: Unreleased changes",
            "1.2 (codename Red) (unreleased)",
            "1.2 - Red [Unreleased]",
            "1.2 rc1",
            "1.2 release candidate 1",
            "1.2 (2026-01-02) - RC1",
            "Beta 1.2",
            "1.2 (unreleased)",
            "Unreleased 1.2",
            # Several versions.
            "1.2 – 1.3",
            "1.2-1.3",
            "[1.2] - [1.3]",
            "1.2 to 1.3",
            "1.2 TO 1.3",
            "1.2 – 1.x",
            "1.2..1.3",
            "1.2.0..1.3.0",
        ):
            with self.subTest(heading=heading):
                self.assert_nothing(f"# {heading}\nA\n# 1.0\nB\n")
        for text in ("", "1.2\n"):
            with self.subTest(text=text):
                self.assert_nothing(text)

    def test_gives_nothing_when_only_the_versions_before_are_there(self):
        for heading in ("1.2 regressions", "1.2 RC1", "Step 1.2"):
            with self.subTest(heading=heading):
                text = f"# 1.3\nc\n### {heading}\nx\n# 1.1\na\n# 1.0\n"
                self.assert_nothing(text)

    def test_does_not_put_versions_together_from_parts(self):
        for text in (
            "# 1.2[3]\nA\n# 1.0\n",
            "1.2\n3 fixes\n===\nA\n# 1.0\n",
            "# 1.2<br>3 fixes\nA\n# 1.0\n",
            "# 1.2![plus](logo)3\nA\n# 1.0\n",
        ):
            with self.subTest(text=text):
                self.assert_nothing(text, new="1.23")

    def test_does_not_take_a_series_for_a_version(self):
        text = (
            "## 1.2.0\nb\n## 1.1.x\nSee [1.1.x](./1.1.x.md)\n"
            "## 1.0.x\nSee [1.0.x](./1.0.x.md)\n"
        )
        self.assert_partial([("1.2.0", "b")], text, "1.0.3", "1.2.0")
        # Something is missing even if there is an older one later on.
        self.assert_partial([("1.2.0", "b")], f"{text}## 0.9.0\n", "1.0.3", "1.2.0")

    def test_does_not_take_several_versions_for_one_in_between(self):
        for heading in ("1.1-1.3", "v1.1-v1.3", "[1.1-1.3]", "1.1-1.x", "1.1 TO 1.3"):
            with self.subTest(heading=heading):
                text = f"# 1.2\nb\n# {heading}\nx\n# 1.0\n"
                self.assert_partial([("1.2", "b")], text)

    def test_is_complete_with_the_old_version_or_an_older_one(self):
        self.assert_complete([("1.2", "b")], "# 1.2\nb\n# 1.0\n")
        self.assert_complete([("1.2", "b")], "# 1.2\nb\n# 0.9\n")
        self.assert_partial([("1.2", "b"), ("1.1", "a")], "# 1.2\nb\n# 1.1\na\n")

    def test_leaves_out_what_is_not_released(self):
        for heading in ("Unreleased", "[Unreleased]", "Unreleased (main)"):
            with self.subTest(heading=heading):
                text = f"# 1.0\na\n# 1.2\nb\n# {heading}\nc\n"
                self.assert_complete([("1.2", "b")], text)

    def test_ends_at_a_heading_above_the_version(self):
        text = "# 1.x\n## 1.2\nb\n# Before\nx\n## 1.0\n"
        self.assert_partial([("1.2", "b")], text)

    def test_tells_when_something_between_can_be_elsewhere(self):
        for text in (
            # After one that is not shown.
            "# 1.2\nb\n# 1.1-rc1\nx\n# 1.1.x\n# 1.0\n",
            # With the oldest one at the top.
            "# 1.0\n# 1.1.x\n# 1.2\nb\n",
            # After what is not released, or only about that.
            "# 1.2\nb\n# Unreleased\n# 1.1.x\n# 1.0\n",
            "# 1.2\nb\n# 1.1.x — previously unreleased fixes\n# 1.0\n",
        ):
            with self.subTest(text=text):
                self.assert_partial([("1.2", "b")], text)
        for text in (
            "# 1.3\n# 1.2.x\n# 1.2\nb\n# 1.0\n",
            "# 1.2\nb\n# 1.0\n# 0.9.x\n# 0.8\n",
            "# 0.8\n# 0.9.x\n# 1.0\n# 1.2\nb\n",
            "# 1.0\n# 1.2\nb\n# 1.3.x\n# 1.4\n",
        ):
            with self.subTest(text=text):
                self.assert_complete([("1.2", "b")], text)

    def test_reads_on_after_deep_lists_and_quotes(self):
        for mark in ("- ", "> "):
            with self.subTest(mark=mark):
                notes = f"{mark * 30}item"
                text = f"# 1.2\n\n{notes}\n\n# 1.1\n\nb\n\n# 1.0\n"
                self.assert_complete([("1.2", notes), ("1.1", "b")], text)

    def test_gives_the_same_only_once(self):
        text = "# 1.2 (2026-01-02)\nb\n# 1.2 (2026-01-02)\nb\n# 1.0\n"
        self.assert_complete([("1.2", "b")], text)
        text = "# 1.2\nb\n# 1.2\nc\n# 1.0\n"
        self.assert_complete([("1.2", "b"), ("1.2", "c")], text)

    def test_tells_when_either_of_the_same_can_be_cut_off(self):
        for text in (
            "# 1.2\nb\n# 1\n# 1.2\nb\n# 1.0\n",
            "# 1.2\nb\n# 1.2\nb\n# 1\n# 1.0\n",
        ):
            with self.subTest(text=text):
                self.assert_partial([("1.2", "b")], text)

    def test_leaves_out_prereleases_unless_the_new_version_is_one(self):
        text = "# 1.2\nc\n# 1.2-rc2\nb\n# 1.2-rc1\na\n# 1.0\n"
        self.assert_complete([("1.2", "c")], text)
        expected = [("1.2-rc2", "b"), ("1.2-rc1", "a")]
        self.assert_complete(expected, text, new="1.2-rc2")


class DefinitionsTest(unittest.TestCase):
    def notes(self, part, rest):
        text = f"# 1.2\n\n{part}\n\n# 1.0\n\n{rest}\n"
        ((_, _, notes),) = choose(text)
        return notes

    def test_adds_what_the_notes_use(self):
        part = "See [#2], [the docs][Docs], ![image][i], `` [e] ` and [x]."
        used = (
            "[#2]: https://tool.example/2\n[docs]: <https://tool.example/a b> 'Title'\n"
            "[i]:\n  https://tool.example/i\n[e]: https://tool.example/e"
        )
        rest = f"[#1]\n\n[#1]: https://tool.example/1\n{used}"
        self.assertEqual(self.notes(part, rest), f"{part}\n\n{used}")

    def test_leaves_the_addresses_as_they_are(self):
        for label, address in (
            ("d", 'https://tool.example/?a=1&amp;amp;b=2 "title"'),
            (r"a\]b", "https://tool.example/"),
            ("x", "https://tool.example/a(b"),
            ("d", "https://tool.example/ (title)"),
        ):
            with self.subTest(label=label):
                definition = f"[{label}]: {address}"
                notes = self.notes(f"See [{label}]", definition)
                self.assertEqual(notes, f"See [{label}]\n\n{definition}")

    def test_adds_nothing_that_is_not_used_or_already_there(self):
        for part in (
            "[a](https://one.example) and `[a]` and ``[a] ` ``",
            "See [a].\n\n[a]: https://two.example",
            "See [^1] and [b] and [c].",
        ):
            with self.subTest(part=part):
                rest = (
                    "[a]: https://two.example\n\n[^1]: Explanation\n\n"
                    "[b]: is explained here\n\n[c]: <not-closed\n\n```\n[b]: https://code.example\n```"
                )
                self.assertEqual(self.notes(part, rest), part)

    def test_keeps_the_address_that_counts_in_the_whole_file(self):
        text = (
            "# 1.2\n[a]\n\n[b]\n\n[b]: https://b.example\n\n# 1.1\n[a]\n\n"
            "[a]: https://first.example\n\n# 1.0.1\n[a]\n\n[a]: https://second.example\n"
        )
        chosen = choose(text)
        self.assertEqual(
            [notes for _, _, notes in chosen],
            [
                "[a]\n\n[b]\n\n[a]: https://first.example\n[b]: https://b.example",
                "[a]\n\n[a]: https://first.example",
                "[a]\n\n[a]: https://first.example",
            ],
        )

    def test_puts_the_address_that_counts_first(self):
        first = "[a]: https://tool.example"
        for own, expected in (
            ("[a]: https://tool.example/2", f"{first}\n\n"),
            ("[a]: https://tool.example 'Title'", f"{first}\n\n"),
            (first, ""),
            (f"{first}\n{first}/2", ""),
        ):
            with self.subTest(own=own):
                notes = f"[a]\n\n{own}\n\nb"
                text = f"{first}\n\n# 1.2\n{notes}\n# 1.0\n"
                ((_, _, shown),) = choose(text)
                self.assertEqual(shown, f"{expected}{notes}")

    def test_finds_definitions_as_markdown_has_them(self):
        label = "x" * 201
        for definition, name in (
            ("[a]: https://tool.example 'It\\'s'", "a"),
            ('[a]: https://tool.example "a\nb"', "a"),
            ("[a]: https://tool.example\n'Title'", "a"),
            ("[a]: <https://tool.example/\\>b>", "a"),
            ("[a]: https://tool.example/a\u3000b", "a"),
            ("[a]: https://tool.example/\u3000", "a"),
            ("[a]: https://tool.example/\u00a0", "a"),
            (f"[{label}]: https://tool.example", label),
            ("[`a`]: https://tool.example", "`a`"),
        ):
            with self.subTest(definition=definition):
                # The first one counts, and what is not one does not.
                rest = (
                    f"[{name}]: javascript:void(0)\n\n[z]: https://z.example\n"
                    f"  {definition}\n[{name}]: https://wrong.example"
                )
                notes = self.notes(f"See [{name}]", rest)
                self.assertEqual(notes, f"See [{name}]\n\n{definition}")

    def test_finds_definitions_in_lists_and_quotes(self):
        for rest in (
            "- [a]:\n  https://tool.example",
            "> [a]:\n> https://tool.example",
            "> - [a]:\n>   https://tool.example",
        ):
            with self.subTest(rest=rest):
                self.assertRegex(
                    self.notes("[a]", rest),
                    r"\A\[a\]\n\n\[a\]:\n *https://tool\.example\Z",
                )
        # What belongs to the address stays.
        notes = self.notes("[a]", "- [a]:\n      >https://tool.example")
        self.assertEqual(notes, "[a]\n\n[a]:\n      >https://tool.example")
        notes = self.notes("[a]", "> [a]:\n>      >https://tool.example")
        self.assertEqual(notes, "[a]\n\n[a]:\n      >https://tool.example")

    def test_adds_what_is_used_before_a_block_that_does_not_end(self):
        for block in ("```\nb", "~~~\n[b]", "<!--\nb", "<pre>\nb"):
            with self.subTest(block=block):
                notes = f"[a]\n\n{block}"
                text = f"[a]: https://a.example\n# 1.0\n# 1.2\n{notes}\n"
                ((_, _, shown),) = choose(text)
                self.assertEqual(shown, f"[a]: https://a.example\n\n{notes}")
        # Those that end by themselves are left as they are.
        for block in ("```\nb\n```", "- ```\n  b", "<div>\nb", "## b"):
            with self.subTest(block=block):
                part = f"[a]\n\n{block}"
                shown = self.notes(part, "[a]: https://a.example")
                self.assertEqual(shown, f"{part}\n\n[a]: https://a.example")

    def test_adds_what_the_cells_of_a_table_use(self):
        part = "| A | B | C |\n|---|---|---|\n| ` | [a] | ` |"
        rest = "[a]: https://a.example"
        self.assertEqual(self.notes(part, rest), f"{part}\n\n{rest}")

    def test_adds_only_what_is_a_link(self):
        rest = "[a]: https://a.example\n[b]: https://b.example"
        for part in (
            "```\n[a]\n```",
            "b\n\n    [a]",
            r"\[a]",
            "<!-- [a] -->",
        ):
            with self.subTest(part=part):
                self.assertEqual(self.notes(part, rest), part)
        for part in ("[a][b]", "[a][b](https://c.example)"):
            with self.subTest(part=part):
                expected = f"{part}\n\n[b]: https://b.example"
                self.assertEqual(self.notes(part, rest), expected)

    def test_leaves_out_what_is_for_the_whole_file(self):
        text = "# 1.2\n[a]\n\n[a]: https://a.example\n[b]: https://b.example\n"
        chosen = choose(text)
        self.assertEqual(chosen, [("1.2", "", "[a]\n\n[a]: https://a.example")])

    def test_does_not_make_much_more_of_the_text(self):
        text = "".join(f"# 1.1.{number}\n[a]\n" for number in range(100))
        text = f"# 1.2\n{text}# 1.0\n\n[a]: https://tool.example/{'a' * 1000}\n"
        self.assertEqual(len(choose(text)), 101)
        with (
            mock.patch.object(changelogs, "LIMIT", 50_000),
            self.assertRaises(changelogs.TooMuchError),
        ):
            choose(text)
        # What is there twice counts once.
        text = "# 1.2\n[a]\n" * 100
        text += f"# 1.0\n\n[a]: https://tool.example/{'a' * 1000}\n"
        with mock.patch.object(changelogs, "LIMIT", 50_000):
            self.assertEqual(len(choose(text)), 1)


class TimeTest(unittest.TestCase):
    def test_does_not_take_long(self):
        for name, text in {
            "deep quotes": f"{'> ' * 60}a\n" * 2000,
            "lists": "- item\n" * 50_000,
            "deep lists": "- " * 100_000,
            "backslashes": "[\\" * 20_000,
            "code": "`a " * 100_000,
            "definitions": "[a]: b\n" * 50_000,
            "no definition": f"[a]:{' ' * 200_000}\nx y",
            "headings": "".join(f"# 1.1\n{number}\n" for number in range(20_000)),
            "versions and definitions": "".join(
                f"# 1.1.{number}\n[{number}]\n\n[{number}]: b\n"
                for number in range(10_000)
            ),
            "other headings": "## a\n" * 20_000,
            "a long number": f"# 1.{'1' * 100_000}\\*\n",
            "a long version": f"# 1.1{'.1' * 50_000}\\*\n",
            "a long name": f"# {'a' * 100_000} b\n",
            "a long suffix": f"# 1.1{'-a' * 50_000}\\*\n",
            "spaces": f"# 1.1{'&#32;' * 20_000}x\n",
            "a table": "a|b\n-|-\n" + "|\n" * 50_000,
            "numbers": f"# {'1.' * 50_000}\n",
        }.items():
            with self.subTest(name=name):
                begin = time.process_time()
                choose(f"# 1.2\n{text}\n# 1.0\n")
                self.assertLess(time.process_time() - begin, 5)

    def test_stops_when_it_takes_too_long(self):
        # What makes the parser go through all of it again and again.
        for name, text in {
            "quotes": ">#\na\n" * 50_000,
            "brackets": "[" * 200_000,
            "a long heading": f"# {'[a](' * 400_000}\n",
            "blocks": "a\n\n" * 500_000,
            "lines": "a\n" * 1_500_000,
        }.items():
            with (
                self.subTest(name=name),
                mock.patch.object(changelogs, "SECONDS", 0.5),
            ):
                begin = time.process_time()
                with self.assertRaises((changelogs.TooMuchError, RecursionError)):
                    choose(f"# 1.2\n{text}\n# 1.0\n")
                self.assertLess(time.process_time() - begin, 2.5)

    def test_stops_when_only_the_last_step_takes_too_long(self):
        # One rule looks at all of this. No text comes after it, or only code.
        for end in ("", "\n\n```\nb"):
            with self.subTest(end=end):
                text = f"# 1.0\n# 1.2\nhello{'_' * 200_000}{end}"
                self.assertEqual(len(choose(text)), 1)
                with (
                    mock.patch.object(changelogs, "SECONDS", 0.05),
                    self.assertRaises(changelogs.TooMuchError),
                ):
                    choose(text)

    def test_counts_only_the_time_of_its_own_thread(self):
        text = "# 1.2\n" + "a\n\n" * 20_000 + "# 1.0\n"
        begin = time.thread_time()
        choose(text)
        alone = time.thread_time() - begin
        is_done = threading.Event()

        def work():
            while not is_done.is_set():
                pass

        others = [threading.Thread(target=work) for _ in range(7)]
        for other in others:
            other.start()
        try:
            with mock.patch.object(changelogs, "SECONDS", alone * 3):
                self.assertEqual(len(choose(text)), 1)
        finally:
            is_done.set()
            for other in others:
                other.join()

    def test_adds_addresses_only_to_what_is_chosen(self):
        address = f"[x]: https://tool.example/{'a' * 1900}"
        others = "".join(f"# 0.{number}\n[x]\n" for number in range(500))
        text = f"# 1.2\n[x]\n# 1.0\n{others}\n{address}\n"
        with mock.patch.object(
            changelogs, "_notes", wraps=changelogs._notes
        ) as notes_of:
            chosen = choose(text)
        self.assertEqual(notes_of.call_count, 1)
        self.assertEqual([notes for _, _, notes in chosen], [f"[x]\n\n{address}"])


class FileTest(unittest.TestCase):
    def test_tells_a_file_from_other_pages(self):
        for url in (
            PAGE,
            "HTTPS://GitHub.com/example/tool/blob/v1.2/docs/NEWS.markdown",
            "https://github.com/example/tool/blob/main/a..b/...md",
            "https://github.com/example/..tool/blob/main/%2e%2ea/CHANGELOG.md",
        ):
            with self.subTest(url=url):
                self.assertTrue(changelogs.is_file(url))
        for url in (
            "https://github.com/example/tool/releases",
            "https://github.com/example/tool/blob/main/news.txt",
            "https://github.com/example/tool/tree/main/CHANGELOG.md",
            "https://tool.example/example/tool/blob/main/CHANGELOG.md",
            f"{PAGE}#1.2",
            f"{PAGE}?plain=1",
            # Not another directory than the one that is there.
            "https://github.com/example/tool/blob/main/../CHANGELOG.md",
            "https://github.com/example/tool/blob/main/docs/../CHANGELOG.md",
            "https://github.com/example/tool/blob/main/./CHANGELOG.md",
            "https://github.com/example/tool/blob/../CHANGELOG.md",
            "https://github.com/example/tool/blob/main/%2e%2E/CHANGELOG.md",
            "https://github.com/example/tool/blob/main/docs/.%2e/CHANGELOG.md",
            "https://github.com/../tool/blob/main/CHANGELOG.md",
            "https://github.com/example/../blob/main/CHANGELOG.md",
            "https://github.com/example/./blob/main/CHANGELOG.md",
        ):
            with self.subTest(url=url):
                self.assertFalse(changelogs.is_file(url))

    def test_does_not_load_the_parser_for_it(self):
        script = (
            "import sys; from bumpnotes import changelogs; "
            f"changelogs.is_file({PAGE!r}); sys.exit('markdown_it' in sys.modules)"
        )
        subprocess.run([sys.executable, "-c", script], check=True)


class FetchTest(OpenedTest):
    def setUp(self):
        super().setUp()
        self.set_sources({"mise:npm:tool": PAGE})
        self.update("mise:npm:tool@latest", "1.0", "1.2", repository=None)
        self.publish_changelog(None)

    def test_shows_what_is_after_the_old_version(self):
        call = self.publish_changelog(
            "# 1.3\r\n\r\nd\r\n\r\n# 1.2 (2026-01-02)\r\n\r\nc\r\n\r\n"
            "# 1.2-rc1\r\n\r\nx\r\n\r\n## 1.1\r\n\r\nb\r\n\r\n# 1.0\r\n\r\na\r\n"
        )
        self.assertEqual(
            self.fetch(1).stdout,
            "━━ 1  mise:npm:tool@latest  1.0 → 1.2\n"
            f"   2 releases  {PAGE}\n\n"
            "── 1.2  2026-01-02\nc\n\n── 1.1\nb\n",
        )
        self.assertEqual(self.calls(), [call])
        # From the cache.
        self.assertEqual(self.outcome(), f"2 releases  {PAGE}")
        self.assertEqual(self.calls(), [])

    def test_reads_the_files_that_are_built_in(self):
        for number, (name, repository, file) in enumerate(
            (
                ("formula:yazi", "sxyazi/yazi", "CHANGELOG.md?ref=main"),
                ("formula:sheldon", "rossmacarthur/sheldon", "RELEASES.md?ref=trunk"),
            ),
            2,
        ):
            with self.subTest(name=name):
                self.update(name, "1.0", "1.2", repository=repository)
                call = self.publish_changelog(
                    f"# 1.2\n{name}\n# 1.0\n", file, repository=repository
                )
                self.assertIn(f"\n── 1.2\n{name}\n", self.fetch(number).stdout)
                self.assertEqual(self.calls(), [call])

    def test_keeps_the_files_apart(self):
        files = {
            "mise:npm:a": "blob/main/a.md",
            "mise:npm:b": "blob/main/b.md",
            "mise:npm:c": "blob/next/a.md",
        }
        repository = "https://github.com/example/tool"
        self.set_sources({name: f"{repository}/{files[name]}" for name in files})
        for name in files:
            self.update(f"{name}@latest", "1.0", "1.2", repository=None)
        for file in ("a.md?ref=main", "b.md?ref=main", "a.md?ref=next"):
            self.publish_changelog(f"# 1.2\nThis is {file}.\n# 1.0\n", file)
        for calls in (3, 0):
            output = self.fetch(2, 3, 4).stdout
            shown = [line for line in output.splitlines() if line.startswith("This")]
            self.assertEqual(
                shown,
                [
                    "This is a.md?ref=main.",
                    "This is b.md?ref=main.",
                    "This is a.md?ref=next.",
                ],
            )
            self.assertEqual(len(self.calls()), calls)

    def test_says_when_older_versions_can_be_elsewhere(self):
        call = self.publish_changelog("# 1.2\n\nb\n\n# 1.1\n\na\n")
        # The second one is from the cache.
        for calls in ([call], []):
            self.assertEqual(self.outcome(), f"2 releases (partial)  {PAGE}")
            self.assertEqual(self.calls(), calls)

    def test_says_what_was_not_found(self):
        for expected, text in (
            ("in the changelog", "# 1.1\n"),
            # Without headings, it is still a file that was looked at.
            ("in the changelog", "1.2\nA\n1.0\nB\n"),
            ("ambiguous headings", "# a 1.2\n# b 1.2\n"),
        ):
            with self.subTest(text=text):
                self.publish_changelog(text)
                self.assertEqual(self.outcome(), f"not found ({expected})  {PAGE}")
                self.age_cache(minutes=11)

    def test_fails_without_the_file(self):
        outcome = f"failed: gh: Not Found (HTTP 404)  {PAGE}"
        self.assertEqual(self.outcome(status=1), outcome)

    def test_fails_with_a_file_that_is_too_large(self):
        self.publish_changelog("# 1.2\n# 1.0\n".ljust(changelogs.LIMIT + 1))
        self.assertEqual(
            self.outcome(status=1), f"failed: the file is too large  {PAGE}"
        )

    def test_reads_a_file_that_is_as_long_as_it_can_be(self):
        # The end of a line counts once, however it is written.
        text = "# 1.2\r\nb\r\n# 1.0\r\n"
        self.publish_changelog(text.ljust(changelogs.LIMIT + text.count("\r")))
        self.assertEqual(self.outcome(), f"1 release  {PAGE}")

    def test_fails_with_a_file_that_is_too_much(self):
        self.publish_changelog(f"# 1.2\n{'>' * 5000}a\n# 1.0\n")
        self.assertEqual(
            self.outcome(status=1), f"failed: the file is too much to read  {PAGE}"
        )

    def test_falls_back_to_old_notes(self):
        self.publish_changelog("# 1.2\nNotes\n# 1.0\n")
        self.fetch(1)
        self.age_cache(days=3)
        self.publish_changelog(None)
        output = self.fetch(1, status=1).stdout
        self.assertRegex(
            output, r"1 release \(cached .*, refresh failed: gh: Not Found"
        )
        self.assertIn("\nNotes\n", output)

    def test_opens_the_page_without_asking(self):
        self.publish_changelog("# 1.2\n# 1.0\n")
        # Without the cache, with it, and with an old one.
        for prepare in (lambda: None, self.outcome, lambda: self.age_cache(days=3)):
            prepare()
            self.calls()
            self.bumpnotes("open", 1)
            self.assertEqual((self.opened(), self.calls()), ([PAGE], []))

    def test_asks_for_the_file_as_the_address_has_it(self):
        address = "https://github.com/example/tool/blob"
        for source, file in (
            (
                "v{version}+1/my%20docs/{{x}}%3F.md",
                "my%20docs/%7B%7Bx%7D%7D%3F.md?ref=v1.2%2B1",
            ),
            # None of this may become another directory or another name.
            ("main/a%2F..%2Fb.md", "a%2F..%2Fb.md?ref=main"),
            ("main/a%FFb.md", "a%FFb.md?ref=main"),
            ("main/📦.md", "%F0%9F%93%A6.md?ref=main"),
        ):
            with self.subTest(source=source):
                self.set_sources({"mise:npm:tool": f"{address}/{source}"})
                call = self.publish_changelog("# 1.2\n# 1.0\n", file)
                self.assertTrue(self.outcome().startswith("1 release  "))
                self.assertEqual(self.calls(), [call])

    def test_does_not_let_a_version_change_the_directory(self):
        self.set_sources({"mise:npm:tool": PAGE.replace("CHANGE", "{version}/CHANGE")})
        self.install("mise:npm:tool@latest", "1.3/../x")
        self.record()
        self.fetch(2, status=1)
        call = "repos/example/tool/contents/1.3%2F..%2Fx/CHANGELOG.md?ref=main"
        self.assertEqual(self.calls(), [call])
        # Going from a word to it is not a downgrade, which would only be linked to.
        self.install("mise:npm:tool@latest", "beta")
        self.record()
        self.install("mise:npm:tool@latest", "..")
        self.record()
        self.assertIn("  beta → ..\n", self.fetch(4).stdout)
        self.assertTrue(self.outcomes(4)[0].startswith("link only  "))
        self.assertEqual(self.calls(), [])

    def test_shows_the_prereleases_before_a_prerelease(self):
        self.install("mise:npm:tool@latest", "1.3-rc2")
        self.record()
        self.publish_changelog("# 1.3-rc2\nb\n# 1.3-rc1\na\n# 1.2\n")
        self.assertEqual(
            self.fetch(2).stdout,
            "━━ 2  mise:npm:tool@latest  1.2 → 1.3-rc2\n"
            f"   2 releases  {PAGE}\n\n── 1.3-rc2\nb\n\n── 1.3-rc1\na\n",
        )

    def test_keeps_the_versions_apart(self):
        call = self.publish_changelog("# 1.3\nc\n# 1.2\nb\n# 1.1\na\n# 1.0\n")
        # Each has the old or the new version of another one.
        names = {"a": ("1.1", "1.2"), "b": ("1.0", "1.3")}
        self.set_sources({f"mise:npm:{name}": PAGE for name in ("tool", *names)})
        for name, (old, new) in names.items():
            self.update(f"mise:npm:{name}@latest", old, new, repository=None)
        for calls in ([call], []):
            for number, expected in (
                (1, "── 1.2\nb\n\n── 1.1\na\n"),
                (2, "── 1.2\nb\n"),
                (3, "── 1.3\nc\n\n── 1.2\nb\n\n── 1.1\na\n"),
            ):
                with self.subTest(number=number, calls=calls):
                    output = self.fetch(number).stdout
                    self.assertEqual(output.partition("\n\n")[2], expected)
                    self.assertEqual(self.calls(), calls)

    def test_only_links_when_there_are_no_notes(self):
        self.install("mise:npm:tool@latest", "1.1")
        self.record()
        self.install("mise:npm:tool@latest", "1.1", build="7")
        self.record()
        self.install("mise:npm:tool@latest", "1.1", build="8")
        self.record()
        self.assertEqual(self.outcomes(2, 3), [f"link only  {PAGE}"] * 2)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
