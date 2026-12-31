"""Run bumpnotes record against made-up brew, mise and copilot commands."""

import fcntl
import json
import os
import plistlib
import signal
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from support import COMMAND, CommandTest

from bumpnotes import checked, history, installed


def formula(name, version, *, linked=True, opt=None, on_request=True, **urls):
    listed = {
        "name": name,
        "versions": [version],
        "linked_version": version if linked else None,
        "optlinked_version": opt or version,
    }
    info = {
        "name": name,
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

    def record(self, *, status=0, warning=""):
        result = self.bumpnotes("record", status=status)
        if warning:
            self.assertIn(warning, result.stderr)
        else:
            self.assertEqual(result.stderr, "")
        return result.stdout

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
                "dependency": False,
                "homepage": "https://tool.example",
                "repository": "example/tool",
            },
        )
        self.assertTrue(items["formula:library"]["dependency"])
        self.assertIsNone(items["formula:library"]["repository"])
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

    def test_shows_only_what_this_run_recorded(self):
        def install(version, *more):
            library = formula("lib", version, on_request=False)
            self.brew([formula("tool", version), library, *more])
            return self.record().splitlines()

        self.assertEqual(
            install("1.0"), ["Recorded 3 items to compare with next time."]
        )
        install("1.1")
        # The numbers are those of list.
        shown = install("1.2")
        self.assertEqual(
            shown,
            [
                "Recorded 2 upgrades.",
                "  4  formula  tool  1.1 → 1.2",
                "     1 dependency change hidden (lib)",
            ],
        )
        self.assertEqual(
            self.bumpnotes("list", "-n1").stdout.splitlines()[1:], shown[1:]
        )
        # There is nothing to read about what is new.
        self.assertEqual(
            install("1.2", formula("new", "1.0")), ["Recorded 1 addition."]
        )

    def test_records_after_an_old_record_it_cannot_read(self):
        self.record()
        self.brew([formula("tool", "1.1")])
        self.record()
        path = self.files()[0]
        path.write_text("")
        self.brew([formula("tool", "1.2")])
        output = self.record(warning=f"cannot number the updates: {path} is damaged")
        self.assertEqual(output, "Recorded 1 upgrade.\n")
        self.assertEqual(self.changes(), {"formula:tool": ("upgrade", "1.1", "1.2")})
        # The same goes for one that cannot be opened, whoever runs the tests.
        path.unlink()
        path.mkdir()
        self.brew([formula("tool", "1.3")])
        output = self.record(warning="cannot number the updates: [Errno")
        self.assertEqual(output, "Recorded 1 upgrade.\n")
        self.assertEqual(self.changes(), {"formula:tool": ("upgrade", "1.2", "1.3")})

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
