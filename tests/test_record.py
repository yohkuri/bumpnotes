"""Run bumpnotes record against made-up brew, mise and copilot commands."""

import argparse
import contextlib
import fcntl
import io
import json
import os
import plistlib
import signal
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from support import COMMAND, CommandTest

from bumpnotes import checked, cli, history, installed, updates


def formula(name, version, *, linked=True, opt=None, on_request=True, **urls):
    listed = {
        "name": name,
        "versions": [version],
        "linked_version": version if linked else None,
        "optlinked_version": opt or version,
    }
    info = {
        "name": name,
        "tap": "homebrew/core",
        "homepage": f"https://{name}.example",
        "urls": {key: {"url": url} for key, url in urls.items()},
        "installed": [{"installed_on_request": on_request}],
    }
    return listed, info


def cask(token, version, *, others=(), app=None, updates=None):
    short, build = app or (None, None)
    listed = {"token": token, "versions": sorted([version, *others])}
    info = {
        "token": token,
        "tap": "homebrew/cask",
        "homepage": f"https://github.com/example/{token}",
        "url": f"https://{token}.example/{token}.dmg",
        "installed": version,
        "auto_updates": updates,
        "bundle_short_version": short,
        "bundle_version": build,
    }
    return listed, info


def tool(*versions):
    return [
        {"version": version, "requested_version": requested, "installed": True}
        for requested, version in versions
    ]


class RecordTest(CommandTest):
    def setUp(self):
        super().setUp()
        self.env["PATH"] += ":/usr/bin:/bin"
        self.brew([formula("tool", "1.0")])
        self.mise({})

    def answer(self, name, value):
        (self.temp / name).write_text(json.dumps(value))
        return f"cat '{self.temp / name}'"

    def brew(self, formulae=(), casks=(), *, info=None):
        """Install these. The info argument replaces what brew info does."""
        listed = {
            "formulae": [listed for listed, _ in formulae],
            "casks": [listed for listed, _ in casks],
        }
        details = {
            "formulae": [info for _, info in formulae],
            "casks": [info for _, info in casks],
        }
        self.shell_command(
            "brew",
            '[ "$HOMEBREW_NO_AUTO_UPDATE$HOMEBREW_NO_ANALYTICS" = 11 ] || exit 9\n'
            'case "$*" in\n'
            f"'list --versions --json') {self.answer('list', listed)} ;;\n"
            f"'info --installed --json=v2') {info or self.answer('info', details)} ;;\n"
            "*) exit 9 ;;\nesac",
        )

    def mise(self, tools):
        self.shell_command(
            "mise",
            f"[ \"$(pwd -P)\" = '{self.home.resolve()}' ] || exit 9\n"
            '[ "$MISE_OFFLINE${MISE_NODE_VERSION-}" = 1 ] || exit 9\n'
            'case "$*" in\n'
            "--version) echo '2026.1.0 macos-arm64 (2026-01-01)' ;;\n"
            f"'ls --current --installed --json') {self.answer('tools', tools)} ;;\n"
            "*) exit 9 ;;\nesac",
        )

    def record(self, *, warning="", **options):
        result = self.bumpnotes("record", **options)
        if warning:
            self.assertIn(warning, result.stderr)
        else:
            self.assertEqual(result.stderr, "")
        return result.stdout

    def update(self, version, **options):
        """Record that the tool has this version now."""
        self.brew([formula("tool", version)])
        return self.record(**options)

    def last(self):
        return checked.load(self.files()[-1].read_bytes())

    def versions(self):
        return {name: item["version"] for name, item in self.last()["items"].items()}

    def changes(self):
        return {
            change["item"]: (
                change["kind"],
                change["old"] and change["old"]["version"],
                change["new"] and change["new"]["version"],
            )
            for change in self.last()["changes"]
        }

    def test_first_run_records_a_baseline(self):
        self.brew(
            [
                formula(
                    "tool",
                    "1.0",
                    opt="0.9",
                    head="https://github.com/other/tool.git",
                    stable="https://github.com/example/tool/archive/1.0.tar.gz",
                ),
                formula("library", "2.0_1", linked=False, on_request=False),
            ],
            [
                cask("app", "3.0,42"),
                cask("font", "latest"),
                cask("left", "latest", others=["1.0"]),
            ],
        )
        self.mise(
            {
                "python": tool(("3.14", "3.14.1"), ("3.15", "3.15.0")),
                "other": tool(("latest", "latest")),
            }
        )
        self.assertIn("Recorded 6 items", self.record())
        self.assertEqual(
            self.versions(),
            {
                "cask:app": "3.0,42",
                "formula:library": "2.0_1",
                "formula:tool": "1.0",
                "mise:mise": "2026.1.0",
                "mise:python@3.14": "3.14.1",
                "mise:python@3.15": "3.15.0",
            },
        )
        record = self.last()
        self.assertEqual((record["format"], record["changes"]), (2, []))
        items = record["items"]
        self.assertEqual(
            items["formula:tool"],
            {
                "version": "1.0",
                "tap": "homebrew/core",
                "dependency": False,
                "homepage": "https://tool.example",
                "repository": "example/tool",
            },
        )
        self.assertTrue(items["formula:library"]["dependency"])
        self.assertIsNone(items["formula:library"]["repository"])
        self.assertEqual(items["cask:app"]["tap"], "homebrew/cask")
        self.assertEqual(items["cask:app"]["repository"], "example/app")
        self.assertFalse(items["cask:app"]["self_updating"])

    def test_writes_nothing_without_a_change(self):
        self.record()
        self.assertEqual(self.record(), "No changes.\n")
        self.assertEqual(len(self.files()), 1)
        # What counts is the last record, not the first one.
        self.brew([formula("tool", "1.1")])
        self.record()
        self.assertEqual(self.record(), "No changes.\n")
        self.assertEqual(len(self.files()), 2)

    def test_finds_the_repository_in_the_metadata(self):
        page = "https://tool.example"
        download, homepage, head = (
            f"https://github.com/example/{name}"
            for name in ("download/archive/1.0.tar.gz", "homepage", "head.git")
        )
        for urls, repository in (
            ((homepage, download, head), "example/download"),
            ((homepage, page, head), "example/homepage"),
            ((page, None, head), "example/head"),
            ((page, page, None), None),
            ((None, "https://github.example/a/b"), None),
        ):
            with self.subTest(urls=urls):
                self.assertEqual(installed._links(*urls)["repository"], repository)

    def test_tells_the_kinds_of_change_apart(self):
        self.brew(
            [
                formula("up", "1.9"),
                formula("revised", "1.0"),
                formula("down", "2.0"),
                formula("past-revision", "1.0_2"),
                formula("to-revision", "1.0.1"),
                formula("gone", "1.0"),
                formula("same", "1.0"),
                formula("respelled", "1.2-3"),
            ]
        )
        self.record()
        self.brew(
            [
                formula("up", "1.10_1"),
                formula("revised", "1.0_2"),
                formula("down", "1.0"),
                formula("past-revision", "1.0.1"),
                formula("to-revision", "1.0_2"),
                formula("same", "1.0"),
                formula("respelled", "1.2.3"),
                formula("new", "1.0"),
            ]
        )
        output = self.record()
        self.assertEqual(
            self.changes(),
            {
                "formula:down": ("downgrade", "2.0", "1.0"),
                "formula:gone": ("removal", "1.0", None),
                "formula:new": ("addition", None, "1.0"),
                "formula:past-revision": ("upgrade", "1.0_2", "1.0.1"),
                "formula:respelled": ("upgrade", "1.2-3", "1.2.3"),
                "formula:revised": ("revision", "1.0", "1.0_2"),
                "formula:to-revision": ("downgrade", "1.0.1", "1.0_2"),
                "formula:up": ("upgrade", "1.9", "1.10_1"),
            },
        )
        self.assertEqual(
            output.splitlines(),
            [
                "Recorded 3 upgrades, 2 downgrades, 1 removal, 1 addition, 1 revision.",
                "  1  formula  down           2.0 → 1.0  (downgrade)",
                "  2  formula  past-revision  1.0_2 → 1.0.1",
                "  3  formula  respelled      1.2-3 → 1.2.3",
                "  4  formula  to-revision    1.0.1 → 1.0_2  (downgrade)",
                "  5  formula  up             1.9 → 1.10_1",
                "     1 revision (revised)",
            ],
        )

    def test_shows_what_this_run_recorded_as_list_does(self):
        def install(tool, library, *more):
            self.brew(
                [formula("tool", tool), formula("lib", library, on_request=False)]
                + [formula(name, "1.0") for name in more]
            )
            return self.record()

        install("1.0", "1.0")
        for number, version in enumerate(("1.1", "1.2", "1.3", "1.4"), 1):
            shown = install(version, version)
            self.assertIn(f"  {2 * number}  formula  tool  ", shown)
            listed = self.bumpnotes("list", "-n1").stdout.partition("\n")[2]
            self.assertEqual(shown, "Recorded 2 upgrades.\n" + listed)
        hidden = "    1 dependency change hidden (lib)"
        for versions, lines in (
            (("1.4", "1.5"), ["Recorded 1 upgrade.", hidden]),
            (("1.4_1", "1.5"), ["Recorded 1 revision.", "    1 revision (tool)"]),
            (
                ("1.4_2", "1.6"),
                ["Recorded 1 upgrade, 1 revision.", f"{hidden}, 1 revision (tool)"],
            ),
        ):
            with self.subTest(versions=versions):
                self.assertEqual(install(*versions).splitlines(), lines)
        # There is nothing to read about what is new.
        self.assertEqual(install("1.4_2", "1.6", "new"), "Recorded 1 addition.\n")

    def test_shows_the_updates_when_only_a_part_was_read(self):
        self.record()
        self.brew([formula("tool", "1.1")], info="exit 1")
        output = self.record(warning="exit status 1")
        self.assertEqual(output, "Recorded 1 upgrade.\n  1  formula  tool  1.0 → 1.1\n")

    def test_shows_this_run_when_another_one_comes_after_it(self):
        self.record()
        self.update("1.1")
        self.files()[-1].rename(self.state / "z.json")
        self.assertEqual(
            self.update("1.2"),
            "Recorded 1 upgrade.\n  1  formula  tool  1.1 → 1.2\n",
        )

    def test_succeeds_when_an_old_record_cannot_be_read(self):
        self.record()
        self.update("1.1")
        path = self.files()[0].rename(self.state / "0  old.json")
        # Nobody writes to the pipe, so reading it would not end without the timeout.
        for number, (reason, replace) in enumerate(
            (
                (f"{path} is damaged", path.touch),
                ("KeyError('format')", lambda: path.write_bytes(checked.dump({}))),
                (f"{path} is not a file", lambda: os.mkfifo(path)),
                (
                    f"[Errno 13] Permission denied: '{path}'",
                    lambda: path.touch(mode=0),
                ),
            ),
            2,
        ):
            with self.subTest(reason=reason):
                if "Permission" in reason and os.geteuid() == 0:
                    self.skipTest("root can read every file")
                path.unlink()
                replace()
                self.assertEqual(
                    self.update(f"1.{number}", timeout=20),
                    f"Recorded 1 upgrade.\nThe updates cannot be shown: {reason}\n",
                )
                self.assertEqual(self.versions()["formula:tool"], f"1.{number}")

    def test_does_not_need_stderr_to_say_so(self):
        self.record()
        self.update("1.1")
        self.files()[0].write_text("")
        self.brew([formula("tool", "1.2")])
        result = self.bumpnotes("record", stderr=self.unread_pipe())
        self.assertIn("Recorded 1 upgrade.\nThe updates cannot", result.stdout)

    def test_does_not_hold_off_other_runs_to_show_the_updates(self):
        self.record()
        self.brew([formula("tool", "1.1")])
        read_run = updates.read_run

        def read(directory, time):
            with (directory / "lock").open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return read_run(directory, time)

        output = io.StringIO()
        with (
            mock.patch.object(updates, "read_run", read),
            mock.patch.dict(os.environ, self.env),
            contextlib.redirect_stdout(output),
        ):
            cli._record(argparse.Namespace())
        self.assertIn("  1  formula  tool  1.0 → 1.1\n", output.getvalue())

    def test_shows_the_updates_where_not_every_character_can_be_written(self):
        self.record()
        self.env["PYTHONIOENCODING"] = "ascii"
        self.assertIn("  tool  1.0 ? 1.1\n", self.update("1.1"))

    def test_has_to_write_only_the_counts(self):
        def install(version):
            self.brew([formula(f"tool{number}", version) for number in range(200)])

        install("1.0")
        self.record()
        counts = "Recorded 200 upgrades.\n"
        with self.subTest("the reader has seen enough"):
            install("1.1")
            with subprocess.Popen(
                [*COMMAND, "record"],
                env=self.env | {"PYTHONUNBUFFERED": "1"},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as process:
                assert process.stdout and process.stderr
                self.assertEqual(process.stdout.readline().decode(), counts)
                process.stdout.close()
                self.assertEqual(process.stderr.read(), b"")
            self.assertEqual(process.returncode, 0)
        with self.subTest("the file is full"):
            install("1.2")
            _, written = self.fill_output(len(counts), "record")
            self.assertEqual(written, counts)
        with self.subTest("not even the counts"):
            install("1.3")
            result, _ = self.fill_output(0, "record", status=1)
            self.assertIn("File too large", result.stderr)

    def test_records_without_an_output(self):
        self.record()
        self.brew([formula("tool", "1.1")])
        result = self.bumpnotes("record", stdout=None, preexec_fn=lambda: os.close(1))
        self.assertEqual(result.stderr, "")
        self.assertEqual(self.changes(), {"formula:tool": ("upgrade", "1.0", "1.1")})

    def test_reads_the_app_of_a_cask_that_updates_itself(self):
        self.brew(casks=[cask("app", "1.0", app=("1.2", "7"), updates=True)])
        self.record()
        self.assertEqual(self.versions()["cask:app"], "1.2")
        self.brew(casks=[cask("app", "1.0", app=("1.2", "8"), updates=True)])
        self.record()
        self.assertEqual(self.changes(), {"cask:app": ("upgrade", "1.2", "1.2")})
        self.assertEqual(self.last()["changes"][0]["new"]["build"], "8")

    def test_asks_the_command_of_a_cask_without_an_app(self):
        self.shell_command("copilot", "echo 'Copilot CLI 1.0.64.'")
        self.brew(casks=[cask("copilot-cli", "1.0.18", updates=True)])
        self.record()
        item = self.last()["items"]["cask:copilot-cli"]
        self.assertEqual((item["version"], item["self_updating"]), ("1.0.64", True))

    def test_takes_the_installed_one_of_several_cask_versions(self):
        self.brew(casks=[cask("app", "1.10", others=["1.9", "1.9.upgrading"])])
        self.record()
        self.assertEqual(self.versions()["cask:app"], "1.10")
        self.brew(casks=[cask("app", "1.11", others=["latest"])])
        self.record()
        self.assertEqual(self.changes(), {"cask:app": ("upgrade", "1.10", "1.11")})

    def test_ignores_versions_chosen_for_one_shell(self):
        self.env["MISE_NODE_VERSION"] = "24"
        self.record()

    def test_reads_an_app_that_the_metadata_does_not_name(self):
        contents = self.temp / "Tailscale.app" / "Contents"
        contents.mkdir(parents=True)
        path = contents / "Info.plist"
        info = {"CFBundleShortVersionString": "1.2", "CFBundleVersion": "101"}
        path.write_bytes(plistlib.dumps(info))
        with (
            mock.patch.object(installed, "APPLICATIONS", self.temp),
            mock.patch.dict(os.environ, self.env),
        ):
            self.brew(casks=[cask("tailscale-app", "1.0", updates=True)])
            item = installed.read_installed().items["cask:tailscale-app"]
            self.assertEqual((item["version"], item["build"]), ("1.2", "101"))
            path.unlink()
            reading = installed.read_installed()
            self.assertEqual(reading.undetermined, {"cask:tailscale-app": {}})
            for broken in (b"", b"<plist>", plistlib.dumps({})):
                with (
                    self.subTest(broken=broken),
                    self.assertRaises(installed.ReadError),
                ):
                    path.write_bytes(broken)
                    installed._app_version("Tailscale.app")

    def test_keeps_an_item_that_could_not_be_read(self):
        self.brew(casks=[cask("app", "1.0", app=("1.2", "7"), updates=True)])
        self.record()
        self.brew([formula("new", "1.0")], [cask("app", "1.0", app=None, updates=True)])
        self.record(warning="could not read the version of cask:app")
        self.assertEqual(self.changes(), {"formula:new": ("addition", None, "1.0")})
        self.assertEqual(self.versions()["cask:app"], "1.2")
        self.assertEqual(self.last()["undetermined"], ["cask:app"])

    def test_does_not_take_what_becomes_readable_for_new(self):
        app = cask("app", "1.0", updates=True)
        warning = "could not read the version of cask:app"
        self.brew([formula("tool", "1.0")], [app])
        self.record(warning=warning)
        self.assertEqual(self.last()["undetermined"], ["cask:app"])
        self.assertEqual(self.record(warning=warning), "No changes.\n")
        self.assertEqual(len(self.files()), 1)
        # It is still known after a run that could not read any cask.
        self.shell_command("brew", "exit 1")
        self.mise({"node": tool(("26", "26.1.0"))})
        self.record(warning="exit status 1")
        self.assertEqual(self.last()["undetermined"], ["cask:app", "formula:tool"])
        for version in ("1.2", "1.3"):
            app = cask("app", "1.0", app=(version, "7"), updates=True)
            self.brew([formula("tool", "1.0")], [app])
            output = self.record()
            self.assertEqual(self.versions()["cask:app"], version)
            if version == "1.2":
                self.assertEqual(output, "No changes.\n")
                self.assertEqual(self.changes(), {})
        self.assertEqual(self.changes(), {"cask:app": ("upgrade", "1.2", "1.3")})

    def test_forgets_an_unreadable_item_that_is_gone(self):
        app = [cask("app", "1.0", updates=True)]
        self.brew([formula("tool", "1.0")], app)
        self.record(warning="cask:app")
        self.brew([formula("tool", "1.0")])
        self.assertEqual(self.record(), "No changes.\n")
        self.brew([formula("tool", "1.0")], [cask("app", "1.0")])
        self.record()
        self.assertEqual(self.changes(), {"cask:app": ("addition", None, "1.0")})

    def test_records_what_is_no_longer_a_dependency(self):
        self.brew([formula("tool", "1.0", on_request=False)])
        self.record()
        self.brew([formula("tool", "1.0")])
        self.assertEqual(self.record(), "No changes.\n")
        self.assertEqual(self.changes(), {})
        self.brew([formula("tool", "1.1")], info="exit 1")
        self.record(warning="exit status 1")
        self.assertIn("  tool  1.0 → 1.1\n", self.bumpnotes("list").stdout)

    def test_keeps_every_item_of_a_command_that_fails(self):
        self.mise({"node": tool(("26", "26.1.0"))})
        self.record()
        for script in (
            "echo broken >&2; exit 1",
            "echo '['",
            "echo '{\"a\": 1}'",
            'echo \'{"formulae": {}, "casks": []}\'',
        ):
            with self.subTest(script=script):
                self.shell_command("brew", script)
                self.assertEqual(self.record(warning="bumpnotes: "), "No changes.\n")
        self.mise({"node": tool(("26", "26.2.0"))})
        self.record(warning="bumpnotes: ")
        self.assertEqual(
            self.changes(), {"mise:node@26": ("upgrade", "26.1.0", "26.2.0")}
        )
        self.assertEqual(self.versions()["formula:tool"], "1.0")
        (self.bin / "mise").unlink()
        output = self.record(status=1, warning="no version could be read")
        self.assertEqual(output, "")

    def test_keeps_the_rest_of_an_item_without_a_version(self):
        self.brew([formula("tool", "1.0", on_request=False)])
        self.record()
        listed, info = formula("tool", "1.0", stable="https://github.com/example/tool")
        self.brew(
            [(listed | {"linked_version": None, "optlinked_version": None}, info)]
        )
        self.record(warning="could not read the version of formula:tool")
        self.brew([formula("tool", "1.1")], info="exit 1")
        self.record(warning="exit status 1")
        self.assertEqual(self.changes(), {"formula:tool": ("upgrade", "1.0", "1.1")})
        item = self.last()["items"]["formula:tool"]
        self.assertEqual(
            (item["dependency"], item["repository"]), (False, "example/tool")
        )

    def test_records_odd_versions(self):
        odd = "9" * 5000 + "\ud800"
        for version in ("1.0", odd, odd + "1"):
            self.brew([formula("tool", version)])
            self.record()
        self.assertEqual(self.changes(), {"formula:tool": ("upgrade", odd, odd + "1")})

    def test_does_not_record_a_version_that_is_not_text(self):
        self.record()
        self.brew([formula("tool", "1.0"), formula("new", 11)])
        output = self.record(warning="formula:new has version 11")
        self.assertEqual(output, "No changes.\n")
        self.brew(casks=[cask("app", "1.0", app=("1.2", []), updates=True)])
        output = self.record(warning="cask:app has version '1.2' and build []")
        self.assertEqual(output, "No changes.\n")

    def test_records_formulae_without_the_metadata(self):
        url = "https://github.com/example/tool"
        app = cask("app", "1.0", app=("1.2", "7"), updates=True)
        self.brew([formula("tool", "1.0", stable=url)], [app])
        self.record()
        self.brew([formula("tool", "1.1")], [app], info="echo broken >&2; exit 1")
        self.record(warning="broken")
        self.assertEqual(self.changes(), {"formula:tool": ("upgrade", "1.0", "1.1")})
        self.assertEqual(
            self.last()["items"]["formula:tool"]["repository"], "example/tool"
        )
        self.assertEqual(self.versions()["cask:app"], "1.2")

    def test_keeps_what_is_known_when_brew_leaves_a_formula_out(self):
        # It does so without an error, such as when it does not trust the tap.
        self.brew([formula("tool", "1.0"), formula("other", "1.0")])
        self.record()
        known = self.last()["items"]["formula:tool"]
        info = json.dumps({"formulae": [], "casks": []})
        listed = [formula("tool", "1.1"), formula("other", "1.0"), formula("new", "1")]
        self.brew(listed, info=f"echo '{info}'")
        self.record()
        items = self.last()["items"]
        self.assertEqual(items["formula:tool"], known | {"version": "1.1"})
        # Which is how the built-in sources can tell that nothing is known.
        self.assertEqual(items["formula:new"], {"version": "1"})

    def test_starts_only_from_a_complete_record(self):
        self.brew([formula("tool", "1.0")], info="exit 1")
        self.record(status=1, warning="has to be complete")
        self.shell_command("brew", "printf 'a\\033[31mb' >&2; exit 1")
        self.record(status=1, warning="failed: ab\n")
        self.assertEqual(self.files(), [])

    def test_does_not_take_an_unreadable_history_for_a_first_run(self):
        with (
            mock.patch.object(Path, "iterdir", side_effect=PermissionError),
            self.assertRaises(PermissionError),
        ):
            history.load_last(self.state)

    def test_refuses_a_record_it_does_not_understand(self):
        self.record()
        path = self.files()[0]
        written = path.read_text()
        damaged = f"{path} is damaged"
        for text, warning in (
            ("", damaged),
            ("{}", damaged),
            (written[:-1], damaged),
            (written.replace('"1.0"', '"1.1"'), damaged),
            (checked.dump({"format": 1}).decode(), "has format 1, not 2"),
        ):
            with self.subTest(text=text):
                path.write_text(text)
                self.record(status=1, warning=warning)
                self.assertEqual([file.read_text() for file in self.files()], [text])

    def test_keeps_the_order_when_the_clock_was_set_back(self):
        self.record()
        record = {**self.last(), "time": "2126-01-02T03:04:05+00:00"}
        self.files()[0].unlink()
        history.save(self.state, record)
        for version in ("1.1", "1.2"):
            self.brew([formula("tool", version)])
            self.record()
        self.assertEqual(len(self.files()), 3)
        self.assertEqual(self.changes(), {"formula:tool": ("upgrade", "1.1", "1.2")})

    def test_an_interrupted_write_leaves_the_last_record(self):
        self.record()
        record = {**self.last(), "time": "2026-01-02T03:04:05+00:00"}
        with (
            mock.patch.object(history.os, "fsync", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            history.save(self.state, record)
        self.assertEqual(len(self.files()), 1)
        self.brew([formula("tool", "1.1")])
        self.record()
        self.assertEqual(self.changes(), {"formula:tool": ("upgrade", "1.0", "1.1")})

    def test_starts_nothing_after_an_interruption(self):
        self.shell_command(
            "mise",
            'if [ "$1" = --version ]; then kill -INT $PPID; sleep 0.5; echo 1.0\n'
            f"else touch '{self.temp / 'listed'}'; echo '{{}}'; fi",
        )
        self.record(status=-signal.SIGINT)
        self.assertFalse((self.temp / "listed").exists())
        self.assertEqual(self.files(), [])

    def test_waits_for_another_run(self):
        self.record()
        with (self.state / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.brew([formula("tool", "1.1")])
            process = subprocess.Popen(
                [*COMMAND, "record"],
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            with self.assertRaises(subprocess.TimeoutExpired):
                process.wait(timeout=1)
            # It has to read both sides after the wait, not before it.
            self.brew([formula("tool", "1.2")])
            path = self.files()[0]
            record = checked.load(path.read_bytes())
            record["items"]["formula:tool"]["version"] = "1.1"
            path.write_bytes(checked.dump(record))
        process.communicate()
        self.assertEqual(process.returncode, 0)
        self.assertEqual(self.changes(), {"formula:tool": ("upgrade", "1.1", "1.2")})


if __name__ == "__main__":
    unittest.main()
