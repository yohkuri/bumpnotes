"""Run bumpnotes fetch on a made-up history, against a made-up gh command."""

import json
import os
import pty
import signal
import sys
import unittest
from datetime import datetime, timedelta
from itertools import pairwise

from support import HistoryTest

from bumpnotes import checked, display, releases, sources
from bumpnotes.updates import Update

GH = """#!{python}
import json, os, signal, sys, time
from pathlib import Path

temp = Path({temp!r})
fields = dict(word.split("=", 1) for word in sys.argv if "=" in word)
repository = fields["owner"] + "/" + fields["name"]
number = int(fields.get("after", 0))
with (temp / "calls").open("a") as calls:
    calls.write(f"{{repository}} {{number}}\\n")
pages = json.loads((temp / "pages.json").read_text())[repository]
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


class SelectTest(unittest.TestCase):
    def assert_selected(self, expected, tags, old, new):
        nodes = [release(tag) if isinstance(tag, str) else tag for tag in tags]
        selected = [node["tagName"] for node in releases.select(nodes, old, new)]
        self.assertEqual(selected, expected.split())

    def test_takes_what_is_after_the_old_version_up_to_the_new_one(self):
        tags = ["v1.11", "v1.10", "v1.9.1", "v1.9", "v1.8"]
        self.assert_selected("v1.10 v1.9.1", tags, "1.9", "1.10")
        tags = ["3.8a", "3.8", "3.7c", "3.7b", "3.7a"]
        self.assert_selected("3.8a 3.8 3.7c 3.7b", tags, "3.7a", "3.8a")

    def test_takes_versions_that_start_with_letters(self):
        tags = ["r3", "tip", "2.5", "r2", "r1"]
        self.assert_selected("r3 r2", tags, "r1", "r3")

    def test_sorts_by_version(self):
        tags = ["v1.3", "v1.1.1", "v1.2", "v1.1"]
        self.assert_selected("v1.3 v1.2 v1.1.1", tags, "1.1", "1.3")

    def test_does_not_need_the_old_version(self):
        self.assert_selected("v1.3 v1.2", ["v1.3", "v1.2", "v1.0"], "1.1", "1.3")

    def test_keeps_to_the_prefix_of_the_new_version(self):
        tags = ["lib-v1.2", "tool-v1.2.1", "lib-v1.1", "tool-v1.1", "v1.1.5", "nightly"]
        self.assert_selected("tool-v1.2.1", tags, "1.1", "1.2.1")
        self.assert_selected("tool-v1.2.1", ["tool-v1.2.1", "v1"], "nightly", "1.2.1")

    def test_does_not_mind_a_v_that_comes_or_goes(self):
        tags = ["v1.3", "1.2", "v1.1"]
        self.assert_selected("v1.3 1.2", tags, "1.1", "1.3")
        self.assert_selected("v1.3 1.2", tags, "v1.1", "v1.3")

    def test_refuses_to_choose_between_products(self):
        with self.assertRaises(releases.AmbiguousError):
            self.assert_selected(
                "", ["tool-v1.2", "lib-v1.2", "lib-v1.1"], "1.1", "1.2"
            )

    def test_gives_nothing_without_the_new_version(self):
        self.assert_selected("", ["v1.3", "v1.1", "v1.0"], "1.0", "1.2")
        # Part of another version.
        self.assert_selected("", ["v11.2.3", "v0.1.2.3", "lib21.2.3"], "1.2.2", "1.2.3")
        # Another spelling, which may be another release.
        self.assert_selected("", ["v1.2+3", "v1.2.2"], "1.2.2", "1.2.3")
        tags = ["v1.2+3", "v1.2.3", "v1.2.2"]
        self.assert_selected("v1.2.3", tags, "1.2.2", "1.2.3")

    def test_leaves_out_prereleases_unless_the_new_version_is_one(self):
        flagged = release("v1.2.1", prerelease=True)
        # Not every project sets the flag.
        tags = ["v1.3", "v1.3-rc.1", "v1.3-beta1", flagged, "v1.2"]
        self.assert_selected("v1.3", tags, "1.2", "1.3")
        self.assert_selected("v1.3-rc.1 v1.3-beta1 v1.2.1", tags, "1.2", "1.3-rc.1")
        self.assert_selected("v1.2.1", tags, "1.2", "1.2.1")


def update(name, old, new, item):
    return Update(1, name, "upgrade", {"version": old}, {"version": new}, item)


class SourcesTest(unittest.TestCase):
    def test_goes_from_the_own_source_to_the_homepage(self):
        item = {"repository": "example/recorded", "homepage": "https://tool.example"}
        own = {"mise:node": "example/own", "formula:tool": "https://own.example"}

        def find(name, item=item):
            source = sources.find(own, update(name, "0.9", "1.0 b", item))
            return source.key[0] if source.key else source.url

        self.assertEqual(find("mise:node@26"), "example/own")
        self.assertEqual(find("formula:tool"), "https://own.example")
        self.assertEqual(find("mise:uv@latest"), "astral-sh/uv")
        self.assertEqual(
            find("mise:python@3"),
            "https://docs.python.org/release/1.0%20b/whatsnew/changelog.html",
        )
        self.assertEqual(find("cask:tool"), "example/recorded")
        self.assertEqual(
            find("cask:tool", item | {"repository": None}), item["homepage"]
        )
        self.assertIsNone(find("cask:tool", {"homepage": "http://tool.example"}))
        self.assertIsNone(find("mise:tool@1", {}))

    def test_removes_only_the_series_from_a_name(self):
        own = {
            "mise:npm:@example/tool": "example/npm",
            "mise:mise": "example/mise",
            "formula:tool@3": "example/formula",
        }
        for name, repository in (
            ("mise:npm:@example/tool@latest", "example/npm"),
            ("mise:mise", "example/mise"),
            ("formula:tool@3", "example/formula"),
        ):
            with self.subTest(name=name):
                source = sources.find(own, update(name, "1_1", "2_1", {}))
                assert source.key
                self.assertEqual(source.key[0], repository)


class CleanTest(unittest.TestCase):
    def test_removes_what_controls_the_terminal(self):
        for text, expected in (
            ("a\x1b[1;31mb\x1b[0mc", "abc"),
            ("a\x1b]0;title\x07b\x1b]8;;https://x.example\x1b\\c", "abc"),
            ("a\x1b]0;open\nb", "a\nb"),
            ("a\x9b31mb\x00\x08\x7f\x1bc", "a31mbc"),
            ("a\u202eb\u2066c\u200f", "abc"),
            ("a\r\nb\rc\td", "a\nb\nc\td"),
            ("a\ud800b", "ab"),
            # A family is several people with joiners in between.
            ("\U0001f468\u200d\U0001f469", "\U0001f468\u200d\U0001f469"),
        ):
            with self.subTest(text=text):
                self.assertEqual(display.clean(text), expected)


class FetchTest(HistoryTest):
    def setUp(self):
        super().setUp()
        self.command("gh", GH.format(python=sys.executable, temp=str(self.temp)))
        self.env["XDG_CACHE_HOME"] = str(self.temp / "cache")
        self.env["XDG_CONFIG_HOME"] = str(self.temp / "config")
        self.items = {}
        self.pages = {}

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

    def calls(self):
        """Give the pages that were asked for since the last time."""
        path = self.temp / "calls"
        calls = path.read_text().splitlines() if path.exists() else []
        path.unlink(missing_ok=True)
        return calls

    def fetch(self, *numbers, **options):
        return self.bumpnotes("fetch", *numbers, **options)

    def fetch_on_terminal(self, status=0):
        terminal, output = pty.openpty()
        self.addCleanup(os.close, terminal)
        try:
            self.fetch(1, status=status, stdout=output)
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

    def cache_entry(self):
        """Give the only file in the cache, and what it holds."""
        (path,) = (self.temp / "cache" / "bumpnotes" / "releases").iterdir()
        return path, checked.load(path.read_bytes())

    def age_cache(self, **age):
        path, entry = self.cache_entry()
        time = datetime.fromisoformat(entry["time"]) - timedelta(**age)
        path.write_bytes(checked.dump(entry | {"time": time.isoformat()}))
        return time

    def test_shows_the_notes_newest_first(self):
        self.update("formula:tool", "1.0_2", "1.2_1")
        self.publish(
            [
                release("v1.2", "New\r\n\r\n- \x1b[31mred\x1b[0m\r\n"),
                release("v1.1", " \r\n"),
                release("v1.0", "Old"),
            ]
        )
        self.assertEqual(
            self.fetch(1).stdout.splitlines(),
            [
                "━━ 1  formula:tool  1.0_2 → 1.2_1",
                "   2 releases  https://github.example/v1.2",
                "",
                "── v1.2  2026-01-02",
                "New",
                "",
                "- red",
                "",
                "── v1.1  2026-01-02",
                "(no text)",
            ],
        )

    def test_takes_the_latest_run_with_updates_by_default(self):
        self.install("formula:lib", "1", dependency=True)
        self.update("formula:tool", "1.0", "1.1")
        self.install("formula:tool", "1.2")
        self.install("cask:app", "1")
        self.install("formula:lib", "2")
        self.record()
        self.install("formula:lib", "3")
        self.record()
        self.publish([release("1.2"), release("1.1"), release("1.0")])
        output = self.fetch().stdout.splitlines()
        self.assertEqual(output[0], "2026-01-04 05:00")
        headings = [line for line in output if line.startswith("━━")]
        self.assertEqual(headings, ["━━ 3  formula:tool  1.1 → 1.2"])

    def test_takes_the_given_updates_in_their_order(self):
        self.install("formula:lib", "1", dependency=True)
        self.install("formula:tool", "1")
        self.record()
        for version in "23":
            self.install("formula:lib", version)
            self.install("formula:tool", version)
            self.record()
        self.publish([release("3"), release("2"), release("1")])
        output = self.fetch(4, 1, 4).stdout.splitlines()
        self.assertEqual(
            [line for line in output if line.startswith("━━")],
            [
                "━━ 4  formula:tool  2 → 3",
                "━━ 1  formula:lib  1 → 2  (dependency)",
            ],
        )

    def test_refuses_an_unknown_number(self):
        self.update("formula:tool", "1", "2")
        result = self.fetch(1, 2, 3, status=1)
        self.assertEqual(result.stdout, "")
        self.assertIn("there is no update 2, 3", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_says_so_when_there_is_nothing_to_fetch(self):
        self.assertEqual(self.fetch().stdout, "No updates to fetch.\n")
        self.update("formula:lib", "1", "2", dependency=True)
        self.assertEqual(self.fetch().stdout, "No updates to fetch.\n")

    def test_reads_on_until_a_page_has_nothing_in_between(self):
        self.update("formula:tool", "1.1.1", "1.4")
        self.publish(
            [release("v1.4")],
            [release("v1.1.1")],
            [release("v1.3"), release("v1.1")],
            [release("v1.2")],
            [release("v1.0"), release("1.4")],
            [release("v0.9")],
        )
        self.assertTrue(self.outcome().startswith("4 releases  "))
        self.assertEqual(len(self.calls()), 5)

    def test_does_not_show_the_notes_of_another_product(self):
        for old, new, pages, expected in (
            ("1.1", "1.2", [["lib-v1.2", "lib-v1.0", "v1.1"]], "not found (ambi"),
            ("1.1", "1.2", [["v1.2", "v1.0", "lib-v1.1"]], "not found (ambi"),
            # The old version of the same product can be on a later page.
            ("2.1", "2.2", [["lib-v2.2", "v2.1"], ["lib-v2.1"]], "1 release  "),
            # Or it was not released, and only looks like part of another tag.
            ("1", "3", [["v3", "v2-rc1"]], "1 release  "),
            ("1", "3", [["tool-v3", "v2-rc1", "v2-rc2"]], "1 release  "),
            ("1.0", "3.0", [["v3.0", "2fa-v1.0", "2fa-v0.9"]], "not found (ambi"),
            ("1.0", "3.0", [["v3.0", "2fa-v1.5", "2fa-2.0", "v1.0"]], "1 release  "),
            ("1.0", "3.0", [["tool-3.0", "tool-v2.0", "tool-v1.0"]], "2 releases  "),
            ("1.0", "3.0", [["tool-v3.0", "tool-2.0", "tool-1.0"]], "2 releases  "),
        ):
            with self.subTest(pages=pages):
                self.pages.clear()
                self.publish(*([release(tag) for tag in page] for page in pages))
                self.assertIn(expected, self.outcome_between(old, new))

    def outcome_between(self, old, new):
        """Give what is said about a new update between these versions."""
        name = f"formula:tool{len(self.items)}"
        self.update(name, old, new, repository="example/tool")
        for path in (self.temp / "cache").rglob("*.json"):
            path.unlink()
        return self.outcomes(len(self.items))[0]

    def test_stops_at_the_limit(self):
        self.update("formula:tool", "1.0", "1.2")
        self.install("formula:tool", "1.3")
        self.record()
        self.publish(
            # That another product has the old version does not settle anything yet.
            [release("v1.2"), release("v1.3", draft=True), release("lib-v1.0")],
            *([release(f"v0.{n}")] for n in range(20)),
        )
        self.assertEqual(
            self.outcomes(1, 2),
            [
                "1 release (partial)  https://github.example/v1.2",
                # Everything that was looked at, including the draft.
                "not found (in the latest 12 releases)"
                "  https://github.com/example/tool/releases",
            ],
        )
        self.assertEqual(len(self.calls()), 2 * releases.PAGE_LIMIT)
        self.assertTrue(self.outcome().startswith("1 release (partial)  "))
        self.assertEqual(self.calls(), [])

    def test_leaves_out_drafts(self):
        self.update("formula:tool", "1.1", "1.3")
        self.publish(
            [release("v1.3", draft=True), release("v1.2"), release("v1.1")],
        )
        self.assertTrue(self.outcome().startswith("not found  "))
        self.publish(
            [release("v1.3"), release("v1.2", draft=True), release("v1.1")],
        )
        self.assertTrue(self.outcome().startswith("1 release  "))

    def test_says_what_was_not_found(self):
        self.update("formula:tool", "1.0", "1.2")
        for expected, tags in (
            ("not found", []),
            ("not found", ["v1.3", "v1.1", "v1.0"]),
            ("not found (ambiguous tags)", ["a-1.2", "b-1.2", "a-1.0"]),
        ):
            with self.subTest(tags=tags):
                self.publish([release(tag, "Other") for tag in tags])
                output = self.fetch(1).stdout
                self.assertIn(f"   {expected}  https://github.com/", output)
                self.assertNotIn("Other", output)
        # Nothing of it is kept, because the release may come later.
        self.publish([release("v1.2"), release("v1.0")])
        self.assertTrue(self.outcome().startswith("1 release  "))

    def test_only_links_to_some(self):
        page = "https://github.com/example/tool/releases"
        self.update("cask:app", "1.0", "1.1", self_updating=True)
        self.update("formula:tool", "1.1", "1.0")
        self.update("mise:python@3", "3.1", "3.2", repository=None)
        self.update("mise:tool@1", "1.1", "1.2", repository=None)
        self.assertEqual(
            self.outcomes(1, 2, 3, 4),
            [
                f"link only  {page}",
                f"link only  {page}",
                "link only  https://docs.python.org/release/3.2/whatsnew/changelog.html",
                "not found (no source)",
            ],
        )
        self.assertEqual(self.calls(), [])

    def test_uses_the_own_sources(self):
        self.update("mise:npm:@example/tool@latest", "1", "2", repository=None)
        self.publish([release("2"), release("1")], repository="example/other")
        path = self.temp / "config" / "bumpnotes" / "sources.toml"
        path.parent.mkdir(parents=True)
        path.write_text('"mise:npm:@example/tool" = "example/other"\n')
        self.assertTrue(self.outcome().startswith("1 release  "))
        for text in (
            '"mise:tool" = "http://tool.example"',
            '"mise:tool" = "tool"',
            '"mise:tool" = 1',
            "mise:tool = ",
        ):
            with self.subTest(text=text):
                path.write_text(text)
                self.assertIn(str(path), self.fetch(1, status=1).stderr)

    def test_shows_the_rest_when_one_fails(self):
        self.install("formula:broken", "1", repository="example/broken")
        self.install("formula:odd", "1", repository="example/odd")
        self.update("formula:tool", "1", "2")
        self.install("formula:broken", "2")
        self.install("formula:odd", "2")
        self.install("formula:tool", "3")
        self.record()
        self.publish("gh: first\nsecond", repository="example/broken")
        self.publish([[]], repository="example/odd")
        self.publish([release("3"), release("2")])
        output = self.fetch(status=1).stdout
        self.assertIn("   failed: gh: first second  https://github.com/", output)
        self.assertIn("   failed: unexpected answer: ", output)
        self.assertIn("   1 release  ", output)

    def test_fails_without_gh(self):
        self.update("formula:tool", "1", "2")
        (self.bin / "gh").unlink()
        self.assertTrue(self.outcome(status=1).startswith("failed: could not run gh"))

    def test_keeps_the_notes_for_a_day(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "First"), release("1")])
        self.fetch(1)
        self.publish([release("2", "Second"), release("1")])
        self.age_cache(hours=23)
        self.calls()
        self.assertIn("First", self.fetch(1).stdout)
        self.assertEqual(self.calls(), [])
        self.age_cache(hours=2)
        self.assertIn("Second", self.fetch(1).stdout)

    def test_falls_back_to_old_notes(self):
        self.update("formula:tool", "1", "3")
        pages = [release("3", "Notes")], [release("2")]
        self.publish(*pages)
        self.fetch(1)
        time = self.age_cache(days=3).astimezone()
        # A failure on a later page counts as well.
        self.publish(pages[0], "gh: no network")
        output = self.fetch(1, status=1).stdout
        # The dates can differ, because only the command has the time zone set.
        self.assertRegex(
            output,
            rf"2 releases \(cached {time:%Y}-.*, refresh failed: gh: no network\)",
        )
        self.assertIn("Notes", output)
        # It is tried again the next time.
        self.publish(*pages)
        self.assertTrue(self.outcome().startswith("2 releases  "))

    def test_forgets_notes_that_are_no_longer_found(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2"), release("1")])
        self.fetch(1)
        self.age_cache(days=2)
        self.publish([release("1")])
        self.assertTrue(self.outcome().startswith("not found  "))
        self.publish("gh: no network")
        self.assertTrue(self.outcome(status=1).startswith("failed: gh: no network"))

    def test_keeps_versions_apart_that_differ_only_in_case(self):
        self.update("formula:tool", "1", "2-RC1")
        self.update("formula:tool", "1", "2-rc1")
        self.publish([release("2-rc1"), release("2-RC1"), release("1")])
        self.assertIn("── 2-RC1 ", self.fetch(1).stdout)
        self.assertIn("── 2-rc1 ", self.fetch(3).stdout)

    def test_can_share_a_directory_with_the_records(self):
        self.env["XDG_CACHE_HOME"] = self.env["XDG_STATE_HOME"]
        self.update("formula:tool", "1", "2")
        self.publish([release("2"), release("1")])
        self.fetch(1)
        self.assertTrue(self.outcome().startswith("1 release  "))

    def test_ignores_a_cache_it_cannot_use(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2"), release("1")])
        self.fetch(1)
        path, entry = self.cache_entry()
        written = path.read_text()
        for text in (
            "",
            written[:-1],
            written.replace("fetched", "partial"),
            checked.dump(entry | {"format": 0}).decode(),
        ):
            with self.subTest(text=text):
                self.calls()
                path.write_text(text)
                self.assertTrue(self.outcome().startswith("1 release  "))
                self.assertEqual(len(self.calls()), 1)

    def test_shows_the_notes_when_they_cannot_be_kept(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "Notes"), release("1")])
        (self.temp / "cache").write_text("")
        self.assertIn("Notes", self.fetch(1).stdout)

    def test_asks_once_for_items_from_the_same_release(self):
        self.install("cask:font-a", "1")
        self.update("cask:font-b", "1", "2")
        for a, b in (("2", "3"), ("3", "4"), ("4", "5")):
            self.install("cask:font-a", a)
            self.install("cask:font-b", b)
            self.record()
        self.publish([release(str(version)) for version in range(5, 0, -1)])
        # Both went from 3 to 4, in different runs.
        output = self.fetch(5, 6, 4).stdout
        self.assertEqual(output.count("3 → 4"), 2)
        self.assertEqual(len(self.calls()), 2)

    def test_starts_nothing_after_an_interruption(self):
        self.update("formula:tool", "1", "2")
        self.publish("interrupt", [release("2")], [release("1")])
        self.assertEqual(self.fetch(1, status=-signal.SIGINT).stderr, "")
        self.assertEqual(len(self.calls()), 1)
        # What a shell runs in the background ignores it.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        self.fetch(1)
        self.assertEqual(len(self.calls()), 3)

    def test_leaves_the_paging_to_bat(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "a\x1b[31mb"), release("1")])
        shown = self.temp / "shown"
        self.command(
            "bat",
            f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\n"
            f"text = sys.stdin.buffer.read()\n"
            f"Path({str(shown)!r}).write_bytes(' '.join(sys.argv[1:]).encode() + text)\n",
        )
        self.fetch_on_terminal()
        text = shown.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("--language=markdown --style=plain━━ 1 "), text)
        self.assertIn("\nab", text)
        # Ctrl-C reaches both, and is for the pager.
        self.command("bat", "#!/bin/sh\nkill -INT $PPID; exit 3\n")
        self.fetch_on_terminal(status=3)
        self.command("bat", "#!/bin/sh\nkill -INT $$\n")
        self.fetch_on_terminal(status=130)
        # Not into a pipe.
        shown.unlink()
        self.assertIn("\nab\n", self.fetch(1).stdout)
        self.assertFalse(shown.exists())

    def test_stops_quietly_when_nobody_reads_on(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "text\n" * 100_000), release("1")])
        reader, writer = os.pipe()
        os.close(reader)
        try:
            for argument in (1, "--help"):
                with self.subTest(argument=argument):
                    result = self.fetch(argument, status=1, stdout=writer)
                    self.assertEqual(result.stderr, "")
        finally:
            os.close(writer)


if __name__ == "__main__":
    unittest.main()
