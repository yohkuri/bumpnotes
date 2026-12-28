"""Run bumpnotes browse and open, against made-up fzf and open commands."""

import argparse
import contextlib
import io
import json
import os
import pty
import shlex
import signal
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from support import OpenedTest, release

from bumpnotes import cli, commands, display, sources

# Runs the commands that it is given for the row next to the prompt, as fzf does,
# from a directory with a module that nothing should import.
FZF = """
import json, os, pty, subprocess, sys, threading
from pathlib import Path

temp = Path({temp!r})
rows = sys.stdin.read().split("\\n")
options = dict(
    option.removeprefix("--").split("=", 1) for option in sys.argv[1:] if "=" in option
)
binds = dict(
    option.removeprefix("--bind=").split(":", 1)
    for option in sys.argv[1:]
    if option.startswith("--bind=")
)
planted = temp / "planted"
planted.mkdir(exist_ok=True)
(planted / "json.py").write_text("raise SystemExit('imported json.py')")
# An empty entry stands for the current directory.
os.environ["PYTHONPATH"] = ":"
if (temp / "history").exists():
    next((temp / "state/bumpnotes").glob("*.json")).unlink()

def run(command, **streams):
    number = rows[0].split(options["delimiter"])[0]
    shell = options["with-shell"].split()
    command = command.replace("{{1}}", "'" + number + "'")
    streams = dict(stderr=subprocess.STDOUT, encoding="utf-8", cwd=planted) | streams
    return subprocess.run([*shell, command], **streams)

seen = {{}}
seen["preview"] = run(options["preview"], stdout=subprocess.PIPE).stdout
terminal, output = pty.openpty()
page = bytearray()

def read():
    # Whatever draws would stop if nobody read it.
    left = False
    while data := os.read(terminal, 65536):
        page.extend(data)
        # It can arrive in two parts.
        if b"(END)" in page and not left:
            os.write(terminal, b"q")
            left = True

threading.Thread(target=read, daemon=True).start()
kind, _, command = binds["enter"].partition("(")
command, _, then = command.rpartition(")")
seen["enter"] = kind, run(
    command, stdout=output, stderr=output, timeout=20
).returncode, then
seen["page"] = page.decode()
kind, _, command = binds["ctrl-o"].partition(":")
seen["ctrl-o"] = kind, run(command, stdout=subprocess.PIPE).stdout
(temp / "seen.json").write_text(json.dumps(seen))
"""

# Only keeps what it is given.
GIVEN = """
import json, os, sys
from pathlib import Path

given = dict(
    rows=sys.stdin.read().split("\\n"), settings=os.environ["FZF_DEFAULT_OPTS"]
)
(Path({temp!r}) / "seen.json").write_text(json.dumps(given))
"""

WAITED = """
import os, signal, time
from pathlib import Path

told = []
signal.signal(signal.SIGHUP, lambda *_: told.append(True))
parent = os.getppid()
os.kill(parent, signal.SIGINT)
os.kill(parent, signal.SIGHUP)
end = time.monotonic() + 5
while not told and time.monotonic() < end:
    time.sleep(0.01)
# Long enough to be told again.
time.sleep(1.5)
(Path({temp!r}) / "waited").write_text(f"{{len(told)}} {{os.getppid() == parent}}")
"""

FETCHING = "fetching ...\n\x1b[2J"
KEYS = "enter: read, ctrl-o: open in the browser, esc: quit"


class BrowseTest(OpenedTest):
    def setUp(self):
        super().setUp()
        self.python_command("fzf", FZF)
        self.shell_command("bat", "/bin/cat")
        # Or less warns about it, and waits for a key.
        self.env["TERM"] = "xterm"

    def browse(self, *arguments):
        """Give what the commands did, or with the other fzf, what it was given."""
        self.bumpnotes("browse", *arguments)
        return json.loads((self.temp / "seen.json").read_text())

    def test_shows_every_update_with_the_latest_first(self):
        self.install("formula:lib", "1", dependency=True)
        self.install("cask:app", "1.0", build="7")
        self.update("formula:tool", "1.0", "1.1")
        self.install("cask:app", "1.0", build="8")
        self.install("formula:lib", "2")
        self.install("formula:tool", "1.0")
        self.record()
        self.python_command("fzf", GIVEN)
        rows = [
            "4\t2026-01-04 05:00  formula:tool  1.1 → 1.0  (downgrade)",
            "3\t2026-01-04 05:00  formula:lib   1 → 2  (dependency)",
            "2\t2026-01-04 05:00  cask:app      1.0 (7) → 1.0 (8)",
            "1\t2026-01-03 05:00  formula:tool  1.0 → 1.1",
        ]
        self.assertEqual(self.browse("--all")["rows"], rows)
        del rows[1]
        self.assertEqual(self.browse()["rows"], rows)

    def test_keeps_an_update_on_one_row(self):
        self.update("cask:app", "1", "2\n9\tx\x1b[31m")
        self.python_command("fzf", GIVEN)
        self.assertEqual(
            self.browse()["rows"], ["1\t2026-01-03 05:00  cask:app  1 → 2 9 x"]
        )

    def test_shows_the_notes_and_opens_them(self):
        self.publish_notes()
        seen = self.browse()
        self.assertIn("━━ 1  formula:tool  1 → 2\n", seen["preview"])
        self.assertIn("\nNotes\n", seen["preview"])
        self.assertEqual(seen["ctrl-o"], ["transform", f"change-header:{KEYS}\n"])
        self.assertEqual(self.opened(), ["https://github.example/2"])
        self.shell_command("open", "echo there is no browser here >&2; exit 1")
        self.assertEqual(
            self.browse()["ctrl-o"][1],
            f"change-header:{KEYS}\n"
            "bumpnotes: could not open formula:tool: \nthere is no browser here\n",
        )

    def test_takes_over_only_the_looks_from_the_user(self):
        self.update("formula:tool", "1", "2")
        self.python_command("fzf", GIVEN)
        options = self.temp / "options"
        options.write_text("# --color=bg:1\n--color fg:#abcdef --filter=x\n")
        self.env["FZF_DEFAULT_OPTS_FILE"] = str(options)
        for given, kept in (
            (
                "--tac --color=bg:#123456,fg+:2 --expect=enter",
                "--color=bg:#123456,fg+:2",
            ),
            ("--color='bg:1' # --color=bogus, don't", "--color=bg:1"),
            ("--color=dark --no-color", "--color=dark --no-color"),
            # These are the prompt.
            ("--prompt --color --color=dark", "--color=dark"),
            ("--prompt --no-color", ""),
            ("--prompt=x --no-color", "--no-color"),
            ("--color --tac", "--color"),
            ("--border-label --no-color", ""),
            ("--no-border-label --no-color", "--no-color"),
            ("--no-color dark --no-color=off", "--no-color"),
            # fzf does not start with this.
            ("--color=dark --color 'light", ""),
        ):
            with self.subTest(given=given):
                self.env["FZF_DEFAULT_OPTS"] = given
                settings = shlex.split(self.browse()["settings"])
                self.assertEqual(settings, ["--color=fg:#abcdef", *kept.split()])
        options.write_text("--color=fg:1\0")
        self.assertNotIn("fg:1", self.browse()["settings"])
        options.write_text("--color 'light\n")
        self.env["FZF_DEFAULT_OPTS"] = "--color=dark"
        self.assertEqual(self.browse()["settings"], "--color=dark")

    def test_passes_only_the_theme_to_bat(self):
        config = self.temp / "batrc"
        config.write_text('--theme="A B"\n--theme-dark C\n--version\n')
        given = {
            "BAT_CONFIG_PATH": str(config),
            "BAT_THEME_DARK": "D",
            "BAT_CACHE_PATH": "cache",
            "BAT_WIDTH": "10",
        }
        kept = {"BAT_THEME_DARK": "D", "BAT_CACHE_PATH": "cache"}
        self.publish_notes()
        self.shell_command("bat", f"/usr/bin/env > {self.shell_path('env')}")
        # With these, bat does not read its file.
        options = {"BAT_OPTS": "--theme-light=E --paging=never"}
        for more, theme in (
            ({}, {"BAT_THEME": "A B"}),
            (options, {"BAT_THEME_LIGHT": "E"}),
        ):
            with self.subTest(more=more), mock.patch.dict(self.env, given | more):
                self.browse()
                self.assertEqual(self.given_environment("BAT"), kept | theme)

    def test_passes_only_some_settings_to_less(self):
        also_kept = {
            "LESSKEY": "keys",
            "LESSHISTFILE": "-",
            "LESSSECURE": "1",
            "LESSSECURE_ALLOW": "edit",
        }
        given = {
            "LESS": "-R --mouse -S --wheel-lines=2 +q",
            "LESSOPEN": "|echo",
            "LESSANSIENDCHARS": "K",
            "LESSCHARSET": "ascii",
        } | also_kept
        kept = {
            "LESS": "--mouse --wheel-lines=2",
            "LESSCHARSET": "utf-8",
        } | also_kept
        script = f"/usr/bin/env > {self.shell_path('env')}"
        with (
            mock.patch.dict(os.environ, given, clear=True),
            self.pager("/bin/sh", "-c", script),
        ):
            display._page("Notes\n", always=True)
        self.assertEqual(self.given_environment("LESS"), kept)

    def given_environment(self, prefix):
        """Give what a command has written of its environment."""
        lines = (self.temp / "env").read_text().splitlines()
        env = dict(line.split("=", 1) for line in lines if "=" in line)
        return {name: value for name, value in env.items() if name.startswith(prefix)}

    def test_takes_over_the_mouse_in_less(self):
        for given, kept in (
            ("--MOUSE --wheel-lines 7", "--MOUSE --wheel-lines 7"),
            ("-R --mous --wheel-line=7", "--mous --wheel-line=7"),
            ("-R--mouse --wheel-lines=7-S", "--mouse --wheel-lines=7"),
            ("-Ptest$--mouse -P--mouse", "--mouse"),
            ("--mouse --wheel-l=7", "--mouse --wheel-l=7"),
            ("--wordwrap --MOU", "--MOU"),
            # less would stop at these.
            ("--moue --wheel-linex=2", ""),
            ("-P--mouse$ --mouse", "--mouse"),
            ("-RPs --mouse$-i", ""),
            ("--prompt= --mouse", ""),
            ("--mouse-x", ""),
            # These are a prompt, a pattern or a name.
            ("--prom=--mouse", ""),
            ("--pat=x --mouse", ""),
            ("P--mouse", ""),
            ("-x4-P--mouse", ""),
            ("--use-backslash -Pab\\$--mouse", ""),
            ("-ttag --mouse", ""),
            ("+q --mouse", ""),
        ):
            with (
                self.subTest(given=given),
                mock.patch.dict(os.environ, {"LESS": given}),
            ):
                self.assertEqual(display._less_environment()["LESS"], kept)

    def test_refuses_numbers_from_another_history(self):
        self.update("formula:one", "1", "2")
        self.update("formula:two", "1", "2")
        self.publish([release("2"), release("1")])
        (self.temp / "history").touch()
        seen = self.browse()
        self.assertIn("the history has changed", seen["preview"])
        self.assertEqual(seen["enter"][1], 1)
        self.assertIn("the history has changed", seen["ctrl-o"][1])
        self.assertEqual((self.calls(), self.opened()), ([], []))

    def test_pages_only_the_full_text(self):
        self.publish_notes()
        # Both show what bat prints.
        self.shell_command("bat", 'echo "$@"')
        seen = self.browse()
        self.assertEqual(seen["enter"], ["execute", 0, "+refresh-preview"])
        options = (
            "--language=markdown --style=plain --no-config --paging=never"
            " --color=always\n"
        )
        self.assertEqual(seen["preview"], FETCHING + options)
        self.assertIn(options.strip(), seen["page"])
        self.assertIn("(END)", seen["page"])

    def test_ends_the_pager_when_the_terminal_closes(self):
        # less can start on a terminal that is still there, and find it closed.
        started = self.temp / "started"
        # The text only comes after a first look at the terminal.
        script = (
            f"read -r line && echo > {self.shell_path('started')}; exec /bin/sleep 30"
        )
        with (
            self.pager("/bin/sh", "-c", script) as terminal,
            ThreadPoolExecutor() as pool,
        ):

            def close():
                self.wait(started.exists)
                terminal.close()

            closing = pool.submit(close)
            start = time.monotonic()
            with self.assertRaises(OSError):
                display._page("Notes\n", always=True)
            self.assertLess(time.monotonic() - start, 10)
            # It was not for another reason.
            closing.result()

    def test_keeps_the_pager_open(self):
        # Longer than between two looks at the terminal. Ctrl-C reaches both.
        script = (
            f"kill -INT $PPID; /bin/sleep 1.5; cat > {self.shell_path('page')}; exit 5"
        )
        # More than fits into a pipe.
        text = "".join(f"{number}\n" for number in range(50_000))
        with self.pager("/bin/sh", "-c", script):
            self.assertEqual(display._page(text, always=True), 5)
        self.assertEqual((self.temp / "page").read_text(), text)

    def test_leaves_interrupts_only_to_the_command(self):
        before = signal.getsignal(signal.SIGINT)
        # It would not end if it had been started with the signal ignored.
        script = "kill -INT $PPID; kill -INT $$; exit 3"
        status = commands.interactive(["/bin/sh", "-c", script], "")
        self.assertEqual(status, -signal.SIGINT)
        self.assertIs(signal.getsignal(signal.SIGINT), before)

    @contextlib.contextmanager
    def pager(self, *command):
        """Put this in the place of less, on a terminal that this gives."""
        terminal, output = pty.openpty()
        with (
            open(terminal, "r+b", buffering=0) as outer,
            open(output, "w") as stdout,
            mock.patch.object(sys, "stdout", stdout),
            mock.patch.object(display, "_LESS", command),
        ):
            yield outer

    def test_shows_the_preview_without_bat(self):
        self.publish_notes()
        # Into a pipe, bat has no part in this.
        notes = self.fetch(1).stdout
        self.pick()
        for script in ("#!/bin/sh\nexit 1\n", "#!/nothing\n", "#!/bin/sh\nkill $$\n"):
            with self.subTest(script=script):
                self.command("bat", script)
                self.assertEqual(self.fetch(1).stdout, notes)

    def test_waits_until_fzf_has_ended(self):
        self.update("formula:tool", "1", "2")
        self.python_command("fzf", WAITED)
        self.bumpnotes("browse", start_new_session=True)
        self.assertEqual((self.temp / "waited").read_text(), "1 True")

    def test_gives_the_status_of_fzf(self):
        self.update("formula:tool", "1", "2")
        for script, status in (
            ("exit 130", 0),
            ("exit 2", 2),
            ("kill -TERM $$", 128 + signal.SIGTERM),
            ("kill -INT $$", 128 + signal.SIGINT),
        ):
            with self.subTest(script=script):
                self.shell_command("fzf", script)
                self.bumpnotes("browse", status=status)

    def test_says_why_there_is_nothing_to_pick(self):
        output = self.bumpnotes("browse").stdout
        self.assertEqual(output, "No updates recorded yet.\n")
        self.update("formula:lib", "1", "2", dependency=True)
        self.assertIn("--all", self.bumpnotes("browse").stdout)
        self.python_command("fzf", GIVEN)
        self.assertEqual(len(self.browse("--all")["rows"]), 1)
        self.update("formula:tool", "1", "2", dependency=False)
        (self.bin / "fzf").unlink()
        self.assertIn("needs fzf", self.bumpnotes("browse", status=1).stderr)


class OpenTest(OpenedTest):
    def open(self, *numbers, status=0):
        result = self.bumpnotes("open", *numbers, status=status)
        self.assertEqual(self.calls(), [])
        return self.opened(), result.stderr

    def test_opens_what_is_known_without_fetching(self):
        page = "https://github.com/example/tool/releases"
        self.update("formula:tool", "1", "2")
        self.assertEqual(self.open(1), ([page], ""))
        self.publish([release("1")])
        self.fetch(1)
        self.calls()
        self.assertEqual(self.open(1), ([page], ""))
        self.age_cache(minutes=11)
        self.publish([release("2"), release("1")])
        self.fetch(1)
        self.calls()
        self.age_cache(days=9)
        self.assertEqual(self.open(1), (["https://github.example/2"], ""))

    def test_opens_a_page_once(self):
        self.install("cask:font-a", "1")
        self.update("cask:font-b", "1", "2")
        self.update("mise:python@3", "3.1", "3.2", repository=None)
        self.install("cask:font-a", "2")
        self.record()
        page = "https://github.com/example/tool/releases"
        python = "https://docs.python.org/release/3.2/whatsnew/changelog.html"
        self.assertEqual(self.open(1, 2, 3), ([page, python], ""))

    def test_tells_a_link_from_anything_else(self):
        for url in (
            "file:///Applications",
            "https://",
            "https://user@",
            "https://[tool",
            "https://tool.example:port/",
            "https://to%6fl.example/",
            "https://tool.example\\@other.example/",
            "https://tool.example:65536/",
            "https://tool.example:0",
            "https://[::1/",
            "https://[abc]/",
            "https://[1.2.3.4]/",
            "http\u017f://tool.example/",
            "https://tool.example/\u202ea",
        ):
            with self.subTest(url=url):
                self.assertFalse(sources.is_link(url))

    def test_opens_only_https(self):
        self.update("formula:tool", "1", "2")
        page = "https://github.com/example/tool/releases"
        self.publish([release("2") | {"url": "file:///Applications"}, release("1")])
        self.assertIn(f"  {page}\n", self.fetch(1).stdout)
        self.calls()
        self.assertEqual(self.open(1), ([page], ""))
        self.update("cask:app", "1", "2", repository=None, homepage="file:///x")
        opened, errors = self.open(2, status=1)
        self.assertEqual(opened, [])
        self.assertIn("no link for cask:app", errors)

    def test_says_so_when_it_cannot_open_something(self):
        self.update("formula:tool", "1", "2")
        self.update("cask:app", "1", "2", repository=None)
        self.assertEqual(len(self.open(1, 2, status=1)[0]), 1)
        for script, status, error in (
            ("exit 3", 3, "could not open formula:tool: open had exit status 3"),
            ("kill -TERM $$", 128 + signal.SIGTERM, "exit status 143"),
            ("printf 'no\\033[31m\\nbrowser' >&2; exit 1", 1, ": no browser\n"),
        ):
            with self.subTest(script=script):
                self.shell_command("open", script)
                self.assertIn(error, self.open(1, status=status)[1])

    def test_says_which_page_it_cannot_open(self):
        for name in ("one", "two"):
            self.update(f"formula:{name}", "1", "2", repository=f"example/{name}")
        script = f'echo "$1" >> {self.shell_path("opened")}\n'
        self.shell_command(
            "open", script + "case $1 in *one*) echo no >&2; exit 1;; esac"
        )
        urls = [
            f"https://github.com/example/{name}/releases" for name in ("one", "two")
        ]
        self.assertEqual(
            self.open(1, 2, status=1),
            (urls, "bumpnotes: could not open formula:one: no\n"),
        )
        # Without an answer, it does not wait again for each of the others.
        self.shell_command("open", script + "exec /bin/sleep 30")
        with (
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(cli, "OPEN_TIMEOUT", 1),
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            self.assertEqual(cli._open(argparse.Namespace(numbers=[1, 2])), 1)
        self.assertEqual(self.opened(), urls[:1])
        self.assertEqual(
            errors.getvalue(),
            "bumpnotes: could not open formula:one, formula:two: no answer from open in"
            " 1 seconds\n",
        )
        (self.bin / "open").unlink()
        self.assertIn("could not open formula:one: ", self.open(1, status=1)[1])

    def test_leaves_space_for_the_reason_in_the_picker(self):
        self.shell_command("open", "echo no >&2; exit 1")
        start = "mise:npm:@example/"
        # Wide characters leave space for fewer of them.
        names = [start + "x" * 200, start + "字" * 200]
        for name in names:
            self.update(name, "1", "2")
        for number, name in enumerate(names, 1):
            self.assertIn(f"{name}: no\n", self.open(number, status=1)[1])
        self.pick()
        for number, kept in enumerate((start + "x" * 42, start + "字" * 14), 1):
            with self.subTest(kept=kept):
                self.assertEqual(
                    self.open(number, status=1)[1],
                    f"bumpnotes: could not open {kept}: no\n",
                )

    def test_needs_the_number_of_an_update(self):
        self.update("formula:tool", "1", "2")
        self.assertIn("required", self.open(status=2)[1])
        self.assertIn("there is no update 2", self.open(1, 2, status=1)[1])


if __name__ == "__main__":
    unittest.main()
