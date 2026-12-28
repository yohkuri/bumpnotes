"""Run bumpnotes browse with the real fzf, bat and less, on a terminal."""

import codecs
import os
import pty
import re
import select
import shlex
import shutil
import signal
import subprocess
import termios
import time
import unittest
from collections import defaultdict
from typing import NamedTuple

from support import COMMAND, OpenedTest, release

PROGRAMS = {name: shutil.which(name) for name in ("fzf", "bat")}
MDCAT = shutil.which("mdcat")
UP, ENTER, CTRL_C, CTRL_O, ESCAPE = "\x1b[A", "\r", "\x03", "\x0f", "\x1b"


class Process(NamedTuple):
    pid: str
    parent: str
    group: str
    state: str
    command: str


def processes():
    columns = "pid=,ppid=,pgid=,stat=,command="
    result = subprocess.run(
        ["ps", "-ax", "-o", columns], capture_output=True, text=True, check=True
    )
    return [Process(*line.split(None, 4)) for line in result.stdout.splitlines()]


class TerminalTest(OpenedTest):
    """Run bumpnotes on a terminal, and press keys there."""

    size = (40, 180)

    def setUp(self):
        super().setUp()
        self.addCleanup(self.end)
        self.env["TERM"] = "xterm-256color"

    def link(self, name, path):
        """Put the real command on PATH."""
        assert path
        (self.bin / name).symlink_to(path)

    def start(self, *arguments):
        """Run bumpnotes with these on a terminal of its own."""
        # A part of the test before can have failed.
        self.end()
        outer, inner = pty.openpty()
        self.terminal = open(outer, "r+b", buffering=0)
        # What is read at once can end within a character.
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        termios.tcsetwinsize(inner, self.size)
        self.process = subprocess.Popen(
            [*COMMAND, *arguments],
            env=self.env,
            stdin=inner,
            stdout=inner,
            stderr=inner,
            # Makes it the terminal that fzf and less open, and that Ctrl-C is for.
            preexec_fn=lambda: os.login_tty(inner),
        )
        os.close(inner)

    def end(self):
        if hasattr(self, "process"):
            # Nothing can end while its output is still to be read.
            self.terminal.close()
            self.process.kill()
            self.process.wait(10)

    def press(self, keys):
        self.terminal.write(keys.encode())

    def draw(self, done, awaited):
        """Read what is drawn until this is done with it, and give that.

        Whatever draws would stop if nobody read it.
        """
        drawn = ""
        end = time.monotonic() + 10
        while not done(drawn):
            status = self.process.poll()
            if time.monotonic() >= end:
                self.fail(f"no {awaited}, status {status}, in {drawn!r}")
            if select.select([self.terminal], [], [], 0.05)[0]:
                try:
                    data = os.read(self.terminal.fileno(), 65536)
                except OSError:
                    # On Linux, the other side was closed.
                    data = b""
                if not data and status is not None:
                    # Nothing else comes.
                    end = 0
                drawn += self.decoder.decode(data)
        return drawn

    def expect(self, text):
        return self.draw(lambda drawn: text in drawn, text)

    def expect_page(self, text):
        """Wait until the pager shows the end of its text, and this in it."""
        drawn = self.expect("(END)")
        self.assertIn(text, drawn)
        return drawn

    def expect_end(self):
        """Give what is still drawn until then."""
        drawn = self.draw(lambda _: self.process.poll() is not None, "end")
        self.assertEqual(self.process.returncode, 0)
        self.terminal.close()
        return drawn


@unittest.skipUnless(MDCAT, "needs mdcat")
class FetchTest(TerminalTest):
    size = (12, 80)

    def test_opens_the_pager_only_for_a_long_text(self):
        self.link("mdcat", MDCAT)
        # This comes before LESS.
        self.env["LESSKEY_CONTENT"] = "#env\nLESS = -N\n"
        self.update("formula:tool", "1", "2")
        for count, is_long in ((3, False), (30, True)):
            with self.subTest(count=count):
                self.clear_cache()
                text = "\n".join(f"line {number}文" for number in range(1, count + 1))
                self.publish([release("2", text), release("1")])
                self.start("fetch", "1")
                drawn = self.expect("line 1文")
                if is_long:
                    self.press("G")
                    drawn += self.expect_page(f"line {count}文")
                    self.press("q")
                drawn += self.expect_end()
                drawn = re.sub(r"\x1b\[[0-9;]*[mK]|\x1b\]8;;\x1b\\", "", drawn)
                self.assertNotRegex(drawn, "1 ━━")
                if not is_long:
                    self.assertRegex(drawn, r"line 1文\s+line 2文\s+line 3文")

    def test_does_not_wait_when_the_terminal_is_unknown(self):
        self.shell_command("mdcat", "/bin/cat")
        self.env["TERM"] = "unknown"
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "End of two"), release("1")])
        self.start("fetch", "1")
        self.assertIn("End of two", self.expect_end())


@unittest.skipUnless(all(PROGRAMS.values()), "needs fzf and bat")
class BrowseTest(TerminalTest):
    def setUp(self):
        super().setUp()
        for name, path in PROGRAMS.items():
            self.link(name, path)
        # Or bat asks the terminal for its colors, and waits for an answer.
        self.env["BAT_THEME"] = "ansi"
        for name in ("one", "two"):
            repository = f"example/{name}"
            self.update(f"formula:{name}", "1", "2", repository=repository)
            # The end is only visible in a pager that was given the whole text.
            node = release("2", f"Notes of {name}\n\nEnd of {name}")
            node["url"] = f"https://github.example/{name}"
            self.publish([node, release("1")], repository=repository)

    def browse(self):
        self.start("browse")

    def start_with_preview(self):
        self.browse()
        self.expect("End of two")

    def quit(self):
        self.press(ESCAPE)
        self.expect_end()

    def test_reads_and_opens_the_update_that_is_picked(self):
        self.start_with_preview()
        self.press(UP)
        self.expect("End of one")
        self.press(ENTER)
        self.expect_page("End of one")
        self.press("q")
        # The list and the preview are drawn again.
        self.expect("End of one")
        self.press(CTRL_O)
        opened = self.temp / "opened"
        self.draw(lambda _: opened.exists() and opened.read_text(), "page")
        self.assertEqual(self.opened(), ["https://github.example/one"])
        # The number in front is not a part of the row.
        self.press("^2026 two")
        self.expect("End of two")
        self.quit()

    @unittest.skipUnless(MDCAT, "needs mdcat")
    def test_lays_out_the_notes(self):
        self.link("mdcat", MDCAT)
        node = release("2", "- **bold** " + "word " * 60 + "\n\nEnd of two")
        self.publish([node, release("1")], repository="example/two")
        self.size = (40, 300)
        self.browse()
        preview = self.expect("End of two")
        self.press(ENTER)
        page = self.expect_page("End of two")
        # What fzf had still to draw comes before.
        page = page[page.rindex("formula:two") :]
        for drawn in (preview, page):
            self.assertIn("bold", drawn)
            self.assertNotIn("**", drawn)
        lines = re.sub(r"\x1b\[[0-9;]*m", "", page).split("\n")
        longest = max(len(line.rstrip()) for line in lines if "word word" in line)
        # Even if there is more space.
        self.assertGreater(longest, 90)
        self.assertLessEqual(longest, 100)
        self.press("q")
        self.expect("End of two")
        self.quit()

    def test_lays_out_the_notes_for_the_preview_and_for_the_pager(self):
        self.shell_command("mdcat", """/bin/cat > /dev/null; echo "$@" End of two""")
        self.size = (40, 145)
        self.browse()
        preview = self.expect("End of two")
        self.press(ENTER)
        page = self.expect_page("End of two")
        columns = [int(re.findall(r"--columns=(\d+)", s)[-1]) for s in (preview, page)]
        self.assertTrue(40 < columns[0] < 90, columns)
        self.assertEqual(columns[1], 100)
        self.press("q")
        self.expect("End of two")
        self.quit()

    def test_gives_the_keys_back_after_an_interruption(self):
        self.start_with_preview()
        self.press(ENTER)
        self.expect_page("End of two")
        self.press(CTRL_C)
        self.expect("End of two")
        self.press(UP)
        self.expect("End of one")
        self.quit()

    def test_does_not_depend_on_the_settings_of_the_user(self):
        config = self.temp / "bat"
        config.write_text("--list-themes\n")
        self.env["LESSOPEN"] = "|-/bin/echo other %s"
        self.env["BAT_CONFIG_PATH"] = str(config)
        self.env["LESS"] = "-EFS +q"
        # This comes before LESS.
        self.env["LESSKEY_CONTENT"] = "#env\nLESS = -EFS\n"
        self.env["BAT_WIDTH"] = "10"
        self.env["FZF_DEFAULT_OPTS"] = "--tac --read0 --bind=esc:ignore"
        options = self.temp / "options"
        options.write_text("--filter=one\n")
        self.env["FZF_DEFAULT_OPTS_FILE"] = str(options)
        node = release("2", "x" * 300 + "\n\nEnd of two")
        self.publish([node, release("1")], repository="example/two")
        self.start_with_preview()
        self.press(ENTER)
        self.assertGreaterEqual(self.expect_page("End of two").count("x"), 300)
        # It would have ended by itself.
        time.sleep(0.3)
        self.press("q")
        self.expect("End of two")
        self.press(UP)
        self.expect("End of one")
        self.quit()

    def test_reads_the_full_text_without_bat(self):
        for script in (None, "exit 1"):
            with self.subTest(script=script):
                (self.bin / "bat").unlink(missing_ok=True)
                if script:
                    self.shell_command("bat", script)
                self.start_with_preview()
                self.press(ENTER)
                self.expect_page("End of two")
                self.press("q")
                self.expect("End of two")
                self.quit()

    def test_shows_that_it_is_still_fetching(self):
        self.start_with_preview()
        with self.hold():
            self.press(UP)
            self.expect("fetching ...")
        self.expect("End of one")
        self.quit()

    def test_opens_the_browser_even_when_it_is_left_at_once(self):
        # Slower than fzf ends.
        self.shell_command(
            "open", f"/bin/sleep 0.3; echo >> {self.shell_path('opened')}"
        )
        for keys, times in ((CTRL_O + ESCAPE, 1), (CTRL_O + CTRL_O + CTRL_C, 2)):
            with self.subTest(times=times):
                self.start_with_preview()
                self.press(keys)
                self.expect_end()
                self.assertEqual(self.opened(), [""] * times)

    def test_leaves_nothing_behind_on_a_closed_terminal(self):
        self.shell_command("open", self.held())
        fetch = "-m bumpnotes fetch 2"
        # The preview is the first one that fetches.
        for key, awaited, count in (
            ("", fetch, 1),
            (ENTER, fetch, 2),
            (CTRL_O, f"{self.bin}/open", 1),
        ):
            with self.subTest(key=key), self.hold() as hold:
                self.clear_cache()
                self.browse()
                self.expect_commands(fetch, 1)
                self.press(key)
                self.expect_commands(awaited, count)
                self.close_and_expect_nothing(hold)

    def test_leaves_no_pager_behind_on_a_closed_terminal(self):
        started = self.temp / "started"
        assert PROGRAMS["bat"]
        real = f'exec {shlex.quote(PROGRAMS["bat"])} "$@"'
        script = (
            f"[ -e {self.shell_path('hold')} ] || {real}\n"
            f"echo > {self.shell_path('started')}; {self.held()}\n"
        )
        for then in (real, "exit 1"):
            with self.subTest(then=then):
                self.shell_command("bat", script + then)
                started.unlink(missing_ok=True)
                self.start_with_preview()
                with self.hold() as hold:
                    self.press(ENTER)
                    self.draw(lambda _: started.exists(), "bat")
                    self.close_and_expect_nothing(hold)

    def test_ends_when_only_browse_is_told_to(self):
        self.start_with_preview()
        os.kill(self.process.pid, signal.SIGHUP)
        self.expect_end()
        # The pager is still the user's to leave, as long as the terminal is there.
        self.start_with_preview()
        self.press(ENTER)
        self.expect_page("End of two")
        os.kill(self.process.pid, signal.SIGHUP)
        # Long enough for fzf to be told as well.
        time.sleep(1.5)
        self.assertTrue(any("less" in each.command for each in self.descendants()))
        self.press("q")
        self.expect_end()

    def held(self):
        """Give the part of a script that waits as long as there is a file."""
        return f"while [ -e {self.shell_path('hold')} ]; do /bin/sleep 0.01; done"

    def close_and_expect_nothing(self, hold):
        """Close the terminal first, and only then let the commands go on."""
        started = {process.pid for process in self.descendants()}
        self.terminal.close()
        hold.unlink()
        # Long enough to open a pager with what was fetched.
        time.sleep(0.5)

        def ended():
            # Whoever started them, they share the terminal with browse. Those that
            # have ended can still be waiting for their parent.
            return not any(
                process.pid in started or process.group == str(self.process.pid)
                for process in processes()
                if not process.state.startswith("Z")
            )

        self.wait(ended)

    def expect_commands(self, text, count):
        """Wait until this many were started that have this in their command."""

        def found(_):
            return sum(text in each.command for each in self.descendants()) >= count

        self.draw(found, text)

    def descendants(self):
        """Give browse, and what it has started."""
        children = defaultdict(list)
        found = []
        for process in processes():
            children[process.parent].append(process)
            if process.pid == str(self.process.pid):
                found.append(process)
        # This goes on with those that it adds.
        for process in found:
            found += children[process.pid]
        return found

    def test_shows_what_a_second_attempt_has_fetched(self):
        self.publish("gh: offline", repository="example/two")
        self.browse()
        self.expect("failed: gh: offline")
        self.publish(
            [release("2", "Back again"), release("1")], repository="example/two"
        )
        self.press(ENTER)
        self.expect_page("Back again")
        self.press("q")
        self.expect("Back again")
        self.quit()

    def test_says_why_the_browser_did_not_open(self):
        self.shell_command("open", "echo no browser >&2; exit 1")
        self.start_with_preview()
        self.press(CTRL_O)
        self.assertIn("could not open formula:two", self.expect("no browser"))
        self.press("zzz")
        self.expect("0/2")
        self.press(CTRL_O)
        # Without a match, nothing is wrong. What was drawn until then does not count.
        end = time.monotonic() + 0.5
        self.draw(lambda _: time.monotonic() >= end, "time")
        # All of it is drawn again.
        termios.tcsetwinsize(self.terminal, (39, 170))
        self.process.send_signal(signal.SIGWINCH)
        drawn = self.expect("0/2")
        self.press("\x15two")
        drawn += self.expect("End of two")
        self.assertNotIn("usage", drawn)
        self.assertNotIn("could not open", drawn)
        self.quit()

    def test_keeps_the_name_visible_in_a_long_error(self):
        self.shell_command("open", f"echo '{'理由' * 99}' >&2; exit 1")
        self.size = (16, 80)
        self.browse()
        self.expect("formula:two")
        self.press(CTRL_O)
        drawn = self.expect("理由")
        self.assertIn("could not open formula:two", drawn)
        self.quit()

    def test_keeps_the_reason_visible_after_a_long_name(self):
        self.shell_command("open", "echo no browser >&2; exit 1")
        self.size = (24, 80)
        for letter in "x字":
            with self.subTest(letter=letter):
                repository = f"example/{ord(letter)}"
                start = f"mise:{ord(letter)}"
                self.update(start + letter * 200, "1", "2", repository=repository)
                node = release("2", f"End of {letter}")
                self.publish([node, release("1")], repository=repository)
                self.browse()
                self.expect(f"End of {letter}")
                self.press(CTRL_O)
                _, _, error = self.expect("no browser").rpartition("could not open")
                self.assertIn(start, error.partition("no browser")[0])
                self.quit()


if __name__ == "__main__":
    unittest.main()
