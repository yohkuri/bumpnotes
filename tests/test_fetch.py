"""Run bumpnotes fetch on a made-up history, against a made-up gh command."""

import os
import signal
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from unittest import mock

from support import ReleasesTest, release

from bumpnotes import cache, checked, display, releases, sources, updates
from bumpnotes.updates import Run, Update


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

        # The "v" belongs to another name, and is not the one before a version.
        self.assert_selected("vr3", ["vr3", "r2", "r1"], "r1", "r3")
        self.assert_selected("vr3", ["vr3", "r3"], "vr2", "vr3")

    def test_leaves_out_products_that_start_with_a_digit(self):
        tags = ["v3", "2fa2-v4", "2fa-v2.5", "2a-v2.5", "2fa_x-v2.5", "v2", "v1"]
        self.assert_selected("v3 v2", tags, "1", "3")
        # Not even when the new version itself looks like one.
        self.assert_selected("", ["3ga-2", "3ga-1", "2"], "1", "3ga-2")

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
        # Also when one of them could not be chosen.
        for tag in (
            "2fa-v2",
            "2fa-2",
            "k3b-2",
            "k3b2",
            "build-2",
            "lib2-dev-v2",
            "lib2-dev-kit-v2",
            "lib2-build-v2",
            "lib2+tools-v2",
            # These could be parts of another version, but nothing tells them apart.
            "r3a2",
            "r3-rc1-2",
        ):
            with (
                self.subTest(tag=tag),
                self.assertRaises(releases.AmbiguousError),
            ):
                self.assert_selected("", [tag, "lib-v2"], "1", "2")

    def test_gives_nothing_without_the_new_version(self):
        self.assert_selected("", ["v1.3", "v1.1", "v1.0"], "1.0", "1.2")
        # Part of another version.
        self.assert_selected("", ["v11.2.3", "v0.1.2.3", "lib21.2.3"], "1.2.2", "1.2.3")
        for tag in (
            "v2.0a2",
            "r3-rc2",
            "r3-rc-2",
            "r3-b2",
            "alpha2",
            "v2.0-build2",
            "v3-rc1+x2",
            "r3a2",
            "alpha-2",
            "tool.2",
            "tool1v2",
            "vBeta2",
            "tool-vRC2",
            "nightly-build-2",
        ):
            with self.subTest(tag=tag):
                self.assert_selected("", [tag, "v1"], "1", "2")
        for tag in (
            "Beta1.2",
            "r3-rc1.2",
            "r3-build1.2",
            "r3build1.2",
            "v1-rc+build1.2",
            "v2+foo-build1.2",
            "v3.0-build1.2",
            "v3.0+build1.2",
            "v3.0-x-1.2",
        ):
            with self.subTest(tag=tag):
                self.assert_selected("", [tag, "v1.0"], "1.0", "1.2")
                self.assert_selected("v1.2", [tag, "v1.2", "v1.0"], "1.0", "1.2")
        self.assert_selected("", ["v1.0+build2025"], "2024", "2025")
        # But a part of a name.
        for tag in ("k3b-2.0", "c++-2.0", "lib2-dev-2.0", "2fa-v2.0", "tool1v2.0"):
            with self.subTest(tag=tag):
                self.assert_selected(tag, [tag, "tool12.0"], "1.0", "2.0")
        self.assert_selected("tool-v2", ["tool-v2", "v1.0-rc1-2"], "1", "2")
        self.assert_selected("nightly-2026", ["nightly-2026"], "2025", "2026")
        self.assert_selected("arc2", ["arc2", "arc1"], "1", "2")
        for tag in ("build-817", "build817"):
            self.assert_selected(tag, [tag], "797", "817")
        self.assert_selected("BUILD-2", ["BUILD-2", "BUILD-1"], "1", "2")
        # Parts of another version do not tell of another product.
        for tag in (
            "r3-rc-2",
            "r3-build2",
            "v3b2",
            "v3-2",
            "v3-build-2",
            "v3rc+build2",
            "beta-build-2",
        ):
            with self.subTest(tag=tag):
                self.assert_selected("v2", ["v2", tag, "v1"], "1", "2")
        # These digits are not those of a version.
        tags = ["tool\uff11v1.5", "tool\uff112.0"]
        self.assert_selected("tool\uff112.0 tool\uff11v1.5", tags, "1.0", "2.0")
        self.assert_selected("v3", ["v3", "v2.0b3", "v1"], "1", "3")
        # Another spelling, which may be another release.
        self.assert_selected("", ["v1.2+3", "v1.2.2"], "1.2.2", "1.2.3")
        tags = ["v1.2+3", "v1.2.3", "v1.2.2"]
        self.assert_selected("v1.2.3", tags, "1.2.2", "1.2.3")

    def test_leaves_out_prereleases_unless_the_new_version_is_one(self):
        flagged = release("v1.2.1", prerelease=True)
        # Not every project sets the flag.
        self.assert_selected("v2", ["v2", "v1.5-a.1", "v1.5b1", "v1"], "1", "2")
        tags = ["v1.3", "v1.3-rc.1", "v1.3-beta1", flagged, "v1.2"]
        self.assert_selected("v1.3", tags, "1.2", "1.3")
        self.assert_selected("v1.3-rc.1 v1.3-beta1 v1.2.1", tags, "1.2", "1.3-rc.1")
        self.assert_selected("v1.2.1", tags, "1.2", "1.2.1")


def update(name, old, new, item):
    return Update(1, name, "upgrade", {"version": old}, {"version": new}, item)


class SourcesTest(unittest.TestCase):
    def test_goes_from_the_own_source_to_the_homepage(self):
        item = {"repository": "example/recorded", "homepage": "https://tool.example"}
        own = {
            "mise:node": "example/own",
            "formula:tool": "https://own.example",
            "cask:calibre": "https://own.example/{version}",
        }

        def find(name, item=item):
            source = sources.find(own, update(name, "0.9", "1.0.2 b", item))
            return source.key[0] if source.key else source.url

        self.assertEqual(find("mise:node@26"), "example/own")
        self.assertEqual(find("formula:tool"), "https://own.example")
        self.assertEqual(find("cask:calibre"), "https://own.example/1.0.2%20b")
        self.assertEqual(find("mise:uv@latest"), "astral-sh/uv")
        self.assertEqual(
            find("cask:inkscape", item | {"repository": None}),
            "https://inkscape.org/release/",
        )
        self.assertEqual(
            find("mise:python@3"),
            "https://docs.python.org/release/1.0.2%20b/whatsnew/changelog.html",
        )
        self.assertEqual(find("cask:tool"), "example/recorded")
        self.assertEqual(
            find("cask:tool", item | {"repository": None}), item["homepage"]
        )
        self.assertIsNone(find("cask:tool", {"homepage": "http://tool.example"}))
        self.assertIsNone(find("mise:tool@1", {}))
        self.assertIsNone(find("cask:tool", {"homepage": "https://tool.example/\0"}))
        # But anything else that is valid.
        for url in ("https://[::1]:8443/notes", "HTTPS://tool.example:65535"):
            self.assertEqual(find("cask:tool", {"homepage": url}), url)
            linked = update("cask:other", "1", "2", {})
            self.assertEqual(sources.find({"cask:other": url}, linked).url, url)
        # A version is not a part of the address.
        own = {"cask:tool": "https://{version}.tool.example"}
        source = sources.find(own, update("cask:tool", "1", "other.example/2", {}))
        self.assertIsNone(source.url)

    def test_has_a_repository_or_a_link_for_every_known_project(self):
        # What is wrong here would only leave the update without a link.
        item = {"repository": None}
        for name, known in sources._BUILT_IN.items():
            with self.subTest(name=name):
                if "://" not in known:
                    # With a dot in the first part, it is a link without https://.
                    self.assertRegex(known, r"\A[\w-]+/[\w.-]+\Z")
                source = sources.find({}, update(name, "1.0", "1.1", item))
                assert source.url
                self.assertNotIn("{", source.url)

    def test_knows_only_the_projects_of_the_official_taps(self):
        own = {"repository": "example/poppler"}
        for item, repository in (
            (own | {"tap": "homebrew/core"}, None),
            # From before the tap was recorded.
            (own, None),
            (own | {"tap": "example/tap"}, "example/poppler"),
            # Without a tap.
            (own | {"tap": None}, "example/poppler"),
        ):
            with self.subTest(item=item):
                key = sources.find({}, update("formula:poppler", "1", "2", item)).key
                self.assertEqual(key and key[0], repository)
        # brew has told nothing about it.
        for item in ({}, {"version": "2"}):
            with self.subTest(item=item):
                source = sources.find({}, update("formula:poppler", "1", "2", item))
                self.assertIsNone(source.url)

    def test_links_to_no_page_of_a_version_for_a_commit(self):
        def find(name, version, own=None):
            item = {"repository": "example/tool"}
            return sources.find(own or {}, update(name, "1", version, item)).url

        releases = "https://github.com/example/tool/releases"
        self.assertEqual(find("formula:tmux", "HEAD-1a2b3c4"), releases)
        self.assertEqual(find("formula:neovim", "HEAD-1a2b3c4_1"), releases)
        self.assertNotEqual(find("formula:tmux", "3.8b"), releases)
        # This page is there for every version.
        self.assertNotEqual(find("formula:poppler", "HEAD-1a2b3c4"), releases)
        # What the user has set is used as it is.
        own = {"formula:tmux": "https://own.example/{version}"}
        self.assertEqual(
            find("formula:tmux", "HEAD-1a2b3c4", own),
            "https://own.example/HEAD-1a2b3c4",
        )

    def test_links_to_a_version_that_cannot_be_encoded(self):
        source = sources.find({}, update("mise:python@3", "1", "2\ud800", {}))
        self.assertEqual(
            source.url, "https://docs.python.org/release/2%3F/whatsnew/changelog.html"
        )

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


class PositionTest(unittest.TestCase):
    def test_allows_only_new_records_at_the_end(self):
        runs = [
            Run(datetime(2026, 1, day, tzinfo=UTC), [], revisions=[])
            for day in range(1, 5)
        ]
        position = updates.position(runs[:3])
        updates.check_position(runs[:3], position)
        updates.check_position(runs, position)
        for changed in ([], runs[1:3], runs[1:], runs[:2], [*runs[1:3], runs[2]]):
            with (
                self.subTest(changed=changed),
                self.assertRaises(updates.ChangedHistoryError),
            ):
                updates.check_position(changed, position)
        with self.assertRaises(updates.ChangedHistoryError):
            updates.check_position(runs, "yes")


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


class FetchTest(ReleasesTest):
    def test_shows_the_notes_newest_first(self):
        self.update("formula:tool", "1.0_2", "1.2_1")
        self.publish(
            [
                release("v1.2", "New\r\n\r\n- \x1b[31mred\x1b[0m\r\n"),
                release("v1.1", " \x1b[31m\r\n"),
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

    def test_keeps_each_heading_on_its_lines(self):
        self.update("cask:an\napp", "1", "2\n━━ 9  x", repository=None)
        lines = self.fetch(1).stdout.splitlines()
        self.assertEqual(
            lines, ["━━ 1  cask:an app  1 → 2 ━━ 9 x", "   not found (no source)"]
        )
        self.assertIn("1 → 2 ━━ 9 x\n", self.bumpnotes("list").stdout)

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
        self.clear_cache()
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
        self.age_cache(minutes=11)
        self.publish(
            [release("v1.3"), release("v1.2", draft=True), release("v1.1")],
        )
        self.assertTrue(self.outcome().startswith("1 release  "))

    def test_says_what_was_not_found(self):
        self.update("formula:tool", "1.0", "1.2")
        for expected, tags in (
            # The last one is the one that is kept.
            ("not found", []),
            ("not found", ["v1.3", "v1.1", "v1.0"]),
            ("not found (ambiguous tags)", ["a-1.2", "b-1.2", "a-1.0"]),
        ):
            with self.subTest(tags=tags):
                self.publish([release(tag, "Other") for tag in tags])
                output = self.fetch(1).stdout
                self.assertIn(f"   {expected}  https://github.com/", output)
                self.assertNotIn("Other", output)
                self.age_cache(minutes=11)

    def test_looks_again_soon_for_what_was_not_found(self):
        self.update("formula:tool", "1.0", "1.2")
        self.publish([release("a-1.2"), release("b-1.2")])
        self.fetch(1)
        self.publish([release("v1.2"), release("v1.0")])
        self.age_cache(minutes=9)
        self.calls()
        self.assertTrue(self.outcome().startswith("not found (ambiguous tags)  "))
        self.assertEqual(self.calls(), [])
        self.age_cache(minutes=2)
        self.assertTrue(self.outcome().startswith("1 release  "))

    def test_only_links_to_some(self):
        page = "https://github.com/example/tool/releases"
        self.install("cask:app", "1.0", build="7", self_updating=True)
        self.record()
        self.install("cask:app", "1.0", build="8")
        self.record()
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

    def test_fetches_for_what_updates_itself(self):
        self.update("cask:app", "1.0", "1.1", self_updating=True)
        self.publish([release("1.1"), release("1.0")])
        self.assertTrue(self.outcome().startswith("1 release  "))

    def test_uses_the_own_sources(self):
        self.update("mise:npm:@example/tool@latest", "1", "2", repository=None)
        self.publish([release("2"), release("1")], repository="example/other")
        name = "mise:npm:@example/tool"
        path = self.set_sources({name: "example/other"})
        self.assertTrue(self.outcome().startswith("1 release  "))
        self.set_sources({name: "https://v{version}.tool.example"})
        self.assertEqual(self.outcome(), "link only  https://v2.tool.example")
        for text in (
            '"mise:tool" = "https://{name}.example"',
            '"mise:tool" = "http://tool.example"',
            '"mise:tool" = "tool"',
            '"mise:tool" = "https://tool.example/\\u0000"',
            '"mise:tool" = "https://?"',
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
        self.shell_command("gh", "kill $$")
        self.assertIn("gh had exit status 143", self.outcome(status=1))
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
        # Without the network, it is not known whether that still holds.
        self.age_cache(minutes=11)
        self.publish("gh: no network")
        self.assertTrue(self.outcome(status=1).startswith("failed: gh: no network"))

    def test_keeps_nothing_without_the_lock(self):
        key = ("example/tool", "1", "2")
        result = releases.Result("not found")
        with (
            mock.patch.dict(os.environ, {"XDG_CACHE_HOME": self.env["XDG_CACHE_HOME"]}),
            mock.patch.object(releases, "fetch", return_value=result),
            mock.patch.object(cache.locks, "locked", side_effect=OSError),
        ):
            # Another run could be writing the same file.
            self.cache_directory().mkdir(parents=True)
            self.assertEqual(cache.fetch(key), result)
            self.assertIsNone(cache.peek(key))

    def test_fetches_the_same_only_once_at_a_time(self):
        self.update("formula:tool", "1", "2")
        good = [release("2", "Notes"), release("1")]
        # A failure does not hold for the other one.
        for first, status in ((good, 0), ("gh: offline", 1)):
            with self.subTest(first=first), ThreadPoolExecutor() as pool:
                self.publish(first)
                with self.hold():
                    runs = [pool.submit(self.fetch, 1, status=status)]
                    self.wait((self.temp / "calls").exists)
                    self.publish(good)
                    runs.append(pool.submit(self.fetch, 1))
                    # Enough for the second one to ask as well, if it did not wait.
                    time.sleep(0.5)
                    self.assertEqual(len(self.calls()), 1)
                outputs = [run.result(timeout=10).stdout for run in runs]
                self.assertEqual(len(self.calls()), status)
                self.assertEqual("Notes" in outputs[0], status == 0)
                self.assertIn("Notes", outputs[1])
                self.clear_cache()

    def fetch_into_cache(self):
        """Fetch the notes, and give the file that they are in."""
        self.publish_notes()
        self.fetch(1)
        return self.cache_entry()[0]

    def test_drops_old_notes_when_the_cache_cannot_be_written(self):
        path = self.fetch_into_cache()
        self.age_cache(days=2)
        # Nothing can be written there.
        blocked = path.with_suffix(".tmp")
        blocked.mkdir()
        mode = blocked.stat().st_mode
        path.chmod(0o400)
        self.publish([release("1")])
        self.assertTrue(self.outcome().startswith("not found  "))
        self.assertFalse(path.exists())
        self.assertEqual(blocked.stat().st_mode, mode)
        self.publish("gh: offline")
        self.assertTrue(self.outcome(status=1).startswith("failed: gh: offline  "))

    def test_leaves_nothing_more_when_the_cache_cannot_be_written(self):
        path = self.fetch_into_cache()
        path.unlink()
        # Nothing can take its place.
        path.mkdir()
        (path / "file").touch()
        self.fetch(1)
        left = sorted(path.parent.iterdir())
        self.fetch(1)
        self.assertEqual(sorted(path.parent.iterdir()), left)
        # Without a file from before, there is nothing to empty either.
        (path / "file").unlink()
        path.rmdir()
        path.with_suffix(".tmp").unlink()
        path.with_suffix(".tmp").mkdir()
        self.fetch(1)
        self.assertFalse(path.exists())

    def test_empties_old_notes_that_it_cannot_delete(self):
        path = self.fetch_into_cache()
        self.age_cache(days=2)
        path.parent.chmod(0o500)
        self.addCleanup(path.parent.chmod, 0o700)
        self.publish([release("1")])
        self.fetch(1)
        self.assertEqual(path.read_bytes(), b"")

    def test_keeps_the_notes_private(self):
        path = self.fetch_into_cache()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        # Also when something is left of a run that was ended.
        self.age_cache(days=2)
        leftover = path.with_suffix(".tmp")
        leftover.touch()
        leftover.chmod(0o644)
        self.fetch(1)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.age_cache(days=2)
        self.publish([release("2", "Changed"), release("1")])
        self.fetch(1, umask=0o477)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertIn("Changed", path.read_text())

    def test_counts_the_age_from_the_end_of_the_fetch(self):
        ended = datetime.max.replace(tzinfo=UTC)

        def fetch(*_):
            nonlocal ended
            ended = datetime.now(UTC)
            return releases.Result("not found")

        with (
            mock.patch.dict(os.environ, {"XDG_CACHE_HOME": self.env["XDG_CACHE_HOME"]}),
            mock.patch.object(releases, "fetch", fetch),
        ):
            cache.fetch(("example/tool", "1", "2"))
        _, entry = self.cache_entry()
        self.assertGreaterEqual(datetime.fromisoformat(entry["time"]), ended)

    def test_keeps_versions_apart_that_differ_only_in_case(self):
        self.update("formula:tool", "1", "2-RC1")
        self.update("formula:tool", "1", "2-rc1")
        self.publish([release("2-rc1"), release("2-RC1"), release("1")])
        # The second time, both have to be in the cache.
        for _ in range(2):
            self.assertIn("── 2-RC1 ", self.fetch(1).stdout)
            self.assertIn("── 2-rc1 ", self.fetch(3).stdout)
            self.publish("gh: offline")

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
        other = {"key": ["example/tool", "2", "3"]}
        for text in (
            checked.dump(entry | other).decode(),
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
        self.publish_notes()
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

    def test_lays_out_the_text_only_on_a_terminal(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "**a**\x1b[31mb"), release("1")])
        shown = self.fetch_on_terminal()
        self.assertIn("\x1b[1ma\x1b[0mb", shown)
        self.assertNotIn("**", shown)
        self.assertIn("\n**a**b\n", self.fetch(1).stdout)

    def test_stops_quietly_when_nobody_reads_on(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "text\n" * 100_000), release("1")])
        writer = self.unread_pipe()
        for argument in (1, "--help"):
            with self.subTest(argument=argument):
                result = self.fetch(argument, status=1, stdout=writer)
                self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
