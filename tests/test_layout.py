"""Run bumpnotes fetch with mdcat, most of the time against a made-up one."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import ReleasesTest, release

from bumpnotes import commands, layout

# Gives back what it gets, except for a heading.
MDCAT = """
import json, re, sys
from pathlib import Path

text = sys.stdin.read()
with (Path({temp!r}) / "mdcat").open("a") as given:
    given.write(json.dumps([sys.argv[1:], text]) + "\\n")
sys.stdout.reconfigure(encoding="utf-8", newline="")
print(re.sub("(?m)^# (.*)", "\\x1b[1m\\\\1\\x1b[0m", text))
"""


def link(url):
    return f"\x1b]8;;{url}\x1b\\"


NO_LINK = link("")


def title(text):
    return f"{NO_LINK}\x1b[0;1;7m{text}\x1b[0m"


class LayoutTest(ReleasesTest):
    def setUp(self):
        super().setUp()
        self.python_command("mdcat", MDCAT)
        self.shell_command("bat", "echo from bat; /bin/cat")
        self.env["TERM"] = "xterm"

    def given(self):
        """Give the arguments and the text that mdcat got each time."""
        return [json.loads(line) for line in self.take_lines("mdcat")]

    def test_lays_out_each_release(self):
        self.update("formula:tool", "1", "3")
        self.publish([release("3", "# New"), release("2", "Old"), release("1")])
        self.pick()
        shown = self.fetch(1).stdout
        parts = [
            title("━━ 1  formula:tool  1 → 3")
            + "\n   2 releases  https://github.example/3",
            title("── 3  2026-01-02"),
            "\x1b[1mNew\x1b[0m",
            title("── 2  2026-01-02"),
            "Old",
        ]
        self.assertEqual(shown, "\n\n".join(parts) + "\n")
        texts = sorted(text for _, text in self.given())
        self.assertEqual(texts, ["\n# New  ", "\nOld\f  "])

    def test_fits_the_text_into_the_preview(self):
        self.publish_notes()
        self.pick()
        for columns, width in (("40", 40), ("300", 100), ("", 80)):
            with self.subTest(columns=columns):
                self.env["FZF_PREVIEW_COLUMNS"] = columns
                self.fetch(1)
                ((arguments, _),) = self.given()
                self.assertIn(f"--columns={width}", arguments)
                self.assertIn("--local", arguments)

    def test_leaves_the_text_alone_elsewhere(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "\n \n    code\n&#27; $"), release("1")])
        shown = self.fetch(1).stdout
        self.assertIn("── 2  2026-01-02\n    code\n&#27; $\n", shown)
        self.assertNotIn("\x1b", shown)
        self.assertEqual(self.given(), [])

    def test_lays_out_the_same_text_once(self):
        shown = self.lay_out("Same", "Other", "Same")
        parts = [f"{title('Title')}\n\n{text}" for text in ("Same", "Other", "Same")]
        self.assertEqual(shown, "\n\n".join(parts) + "\n")
        self.assertEqual(len(self.given()), 2)

    def test_uses_bat_when_mdcat_fails(self):
        self.update("formula:tool", "1", "3")
        self.publish([release("3", "bad"), release("2", "# Old"), release("1")])
        self.pick()
        for failure in (
            "exit 1",
            "kill $$",
            "printf '\\377'",
            "printf '\\377'; exit 1",
        ):
            with self.subTest(failure=failure):
                self.fail_for("bad", failure)
                shown = self.fetch(1).stdout
                self.assertIn("from bat", shown)
                self.assertIn("\n# Old\n", shown)
        self.command("mdcat", "#!/nothing\n")
        self.assertIn("from bat", self.fetch(1).stdout)

    def fail_for(self, text, failure, otherwise=""):
        """Have mdcat do this for a text, and something else for the others."""
        self.shell_command(
            "mdcat", f"case $(/bin/cat) in *{text}*) {failure};; *) {otherwise};; esac"
        )

    def lay_out(self, *texts):
        with mock.patch.dict(os.environ, self.env):
            return layout.lay_out([("Title", text) for text in texts], 80)

    def test_does_not_wait_for_long(self):
        self.fail_for("bad", f"echo > {self.shell_path('started')}; exec /bin/sleep 30")
        with mock.patch.object(layout, "TIMEOUT", 2):
            self.assertIsNone(self.lay_out("bad"))
        self.assertTrue((self.temp / "started").exists())

    def test_ends_the_others_when_one_has_failed(self):
        started = self.temp / "started"
        # The others have started by then, and would take longer than the test may.
        self.fail_for(
            "bad",
            f"while [ ! -e {self.shell_path('started')} ]; do /bin/sleep 0.01; done; "
            "exit 1",
            f"echo $$ >> {self.shell_path('started')}; exec /bin/sleep 60",
        )
        others = [str(number) for number in range(500)]
        for texts in (["bad"], ["slow", "bad"]):
            with (
                self.subTest(texts=texts),
                mock.patch.object(layout, "TIMEOUT", 60),
                mock.patch.object(layout, "_prepare", wraps=layout._prepare) as prepare,
            ):
                started.unlink(missing_ok=True)
                begin = time.monotonic()
                self.assertIsNone(self.lay_out(*texts, *others))
                self.assertLess(time.monotonic() - begin, 30)
                # They end right after that.
                self.wait(lambda: not self.running(started))
                self.assertLess(prepare.call_count, 100)

    def running(self, numbers):
        """Give the processes that still run of those that have left their number."""
        listed = subprocess.run(
            ["ps", "-ax", "-o", "pid="], capture_output=True, check=True
        )
        return {int(number) for number in listed.stdout.split()} & {
            int(number) for number in numbers.read_text().split()
        }

    def test_says_how_a_command_has_failed(self):
        stopped = threading.Event()
        stopped.set()
        with self.assertRaises(subprocess.TimeoutExpired):
            commands.filtered(["/nothing"], "", {}, stopped=stopped)
        begin = time.monotonic()
        with (
            mock.patch.object(subprocess.Popen, "communicate", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            commands.filtered(["/bin/sleep", "30"], "", {})
        self.assertLess(time.monotonic() - begin, 20)
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            script = "echo a; exec /bin/sleep 30"
            commands.filtered(["/bin/sh", "-c", script], "", {}, timeout=0.5)
        self.assertEqual(caught.exception.timeout, 0.5)
        self.assertEqual(caught.exception.output, b"a\n")
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            commands.filtered(["/bin/sh", "-c", "/bin/cat; exit 3"], "text", {})
        self.assertEqual(caught.exception.returncode, 3)
        self.assertEqual(caught.exception.output, "text")

    def test_does_not_take_long_for_a_text_that_repeats(self):
        # Not what other programs take.
        begin = time.process_time()
        for start, repeated, end in (
            ("a", " ", "|b\n:-|-"),
            ("a|b\n:-", " ", "x"),
            ("a|b\n:-", " | -", "x"),
            ("", "- ", "x"),
            ("", "a `b\n", ""),
            ("https://a.example/", "(", ""),
            ("https://a.example/", ";", ""),
            ("https://a.example/", "[]", "]"),
            ("https://", "$a", ".example/"),
            ("", "<https://a.example", ""),
            ("[a](https://a.example/", "(", ""),
            ("", "|" + " " * 9 + ":\n", ""),
            ("", "https://$a.example/", ""),
        ):
            layout._prepare(start + repeated * 100_000 + end)
        self.assertLess(time.process_time() - begin, 10)

    def test_does_not_lay_out_too_much(self):
        with mock.patch.object(layout, "LIMIT", 10):
            self.assertIsNotNone(self.lay_out("12345", "12345"))
            self.assertIsNone(self.lay_out("12345", "123456"))
        # Each line of a link has all of it again.
        self.shell_command("mdcat", f"/bin/cat {self.shell_path('output')}")
        text = "a\n" * 100
        (self.temp / "output").write_text(
            f"{link('https://tool.example/')}{text}{NO_LINK}"
        )
        # With the start and the end, it takes 28 characters for each of the 101 lines.
        for limit, texts, is_shown in (
            (2827, ["a"], False),
            (2828, ["a"], True),
            (5655, ["a", "b"], False),
            (5655, ["a", "a"], False),
            (5656, ["a", "b"], True),
        ):
            with (
                self.subTest(limit=limit, texts=texts),
                mock.patch.object(layout, "LIMIT", limit),
            ):
                self.assertEqual(self.lay_out(*texts) is not None, is_shown)

    def test_gives_up_without_a_character_that_is_free(self):
        self.assertIsNotNone(self.lay_out("".join(layout._STAND_INS[5:])))
        self.assertIsNone(self.lay_out("".join(layout._STAND_INS[4:])))

    def test_shows_only_colors_and_links_to_web_pages(self):
        self.shell_command("mdcat", f"/bin/cat {self.shell_path('output')}")
        page = f"{link('https://tool.example/a')}a{NO_LINK}"
        outer, inner = link("https://tool.example/b"), link("https://tool.example/c")
        for output, shown in (
            (page, page),
            ("\x1b[31ma\x1b[0m", "\x1b[31ma\x1b[0m"),
            (f"{link('file:///x')}a{NO_LINK}", f"a{NO_LINK}"),
            # One within another.
            (
                f"{outer}a\nb{inner}c\nd{NO_LINK}{NO_LINK}",
                f"{outer}a{NO_LINK}\n{outer}b"
                f"{inner}c{NO_LINK}\n{inner}d{NO_LINK}{NO_LINK}",
            ),
            ("\x1b[2Ja\x1b]0;b\x07c\x9bd\u202ee", "acde"),
        ):
            with self.subTest(output=output):
                (self.temp / "output").write_text(output)
                self.assertEqual(
                    self.lay_out("Notes"), f"{title('Title')}\n\n{shown}\n"
                )


@unittest.skipUnless(shutil.which("mdcat"), "needs mdcat")
class MdcatTest(unittest.TestCase):
    """Check that mdcat shows what GitHub does."""

    def lay_out(self, text, width=80, **env):
        path = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
        with mock.patch.dict(os.environ, path | env, clear=True):
            shown = layout.lay_out([("Title", text)], width)
        assert shown
        self.assertTrue(shown.endswith("\n"))
        return shown.partition("\n\n")[2].removesuffix("\n")

    def plain(self, text):
        """Give the lines without the colors."""
        shown = re.sub(r"\x1b\[[0-9;]*m|\x1b\]8;;.*?\x1b\\", "", self.lay_out(text))
        self.assertNotIn("\x1b", shown)
        return shown

    def assert_plain(self, *cases):
        for text, shown in cases:
            with self.subTest(text=text):
                self.assertEqual(self.plain(text), shown)

    def test_lays_out_markdown(self):
        shown = self.lay_out("## New\n\n- **One** [page](https://tool.example/$a:b)\n")
        self.assertIn("\x1b[1mOne\x1b[0m", shown)
        self.assertIn(link("https://tool.example/$a:b"), shown)
        self.assertNotRegex(shown, r"##|\*\*|\]\(")

    def test_keeps_the_lines(self):
        self.assert_plain(
            ("One\nTwo\n\n- a\n  b\n- c", "One\nTwo\n\n• a\n  b\n• c"),
            ("Do not\ninstall\n---", "━━ Do not\ninstall"),
            (
                "```sh\nfoo \\\n  --bar\n\n\tbaz\n```\nx",
                "foo \\\n  --bar\n\n\tbaz\n\n\nx",
            ),
            ("    code\n      more", "code\n  more"),
            # As they are, because somebody could copy them.
            ("```\na \\\nb   \nc\t\nd\n```", "a \\\nb   \nc\t\nd"),
            ("~~~\na  \nb\n~~~", "a  \nb"),
            ("```md\na|b\n:-|-  \n:a|b\n```", "a|b\n:-|-  \n:a|b"),
            ("~~~\na|b\n| :-|-\n|  :\n:-|\n~~~", "a|b\n| :-|-\n|  :\n:-|"),
            ("```sh\n:-\n:-|-\n```", ":-\n:-|-"),
            # There, each character has a color of its own.
            (
                "```js\n`a\nb -\n|  :\n:-|-\n| :\nc \n```",
                "`a\nb -\n|  :\n:-|-\n| :\nc ",
            ),
            ("a| :b &#124;  :c\n\nd\n:-|", "a| :b |  :c\n\nd\n:-|"),
            ("a|       :b `|       :`", "a|       :b |       :"),
            ("a `b\nc` ``d`\ne``\nf", "a b c d` e\nf"),
            ("a ` b\nc\n\nd ` e", "a ` b\nc\n\nd ` e"),
            (r"a \` b" "\nc\nd ` e", "a ` b\nc\nd ` e"),
            ("```\n`\n```\na\nb\n`c`", "`\n\n\na\nb\nc"),
            ("a ` b\nc\n~~~\n`\n~~~", "a ` b\nc\n\n\n`"),
            ("> a ` b\n> c\n>\n> d ` e", "│ a ` b\n│ c\n│ \n│ d ` e"),
            ("a ```b\nc``` d", "a b c d"),
            ("```\na\n```\nb\nc ```d```", "a\n\n\nb\nc d"),
            ("a ` b\nc\n- d ` e", "a ` b\nc\n\n• d ` e"),
            ("a ` b\nc\n1. ~~~\n   `\n   ~~~", "a ` b\nc\n\n 1. \n\n        `\n  "),
            ("~~~\na ``` b  \nc ``` d -  \ne -\n~~~", "a ``` b  \nc ``` d -  \ne -"),
            (r"a\\`b" "\nc`", r"a\b c"),
            ("a `b\nc\n2. d` e", "a b c 2. d e"),
            ("a `b#\nc` d", "a b# c d"),
            ("a `b\n` c", "a b  c"),
            ("a `b\n#c\nd` e", "a b #c d e"),
            (f"`{'a' * 81}\nb` c", f"{'a' * 81}\nb c"),
            (f"- `{'a' * 81}\n  b` c", f"• \n  {'a' * 81}\n  b c"),
            ("1. `a\n   `\n   b\n   c", " 1. a\n    b\n    c"),
            (f"> `{'a' * 81}#\n> b` c", f"│ {'a' * 81}#\n│ b c"),
            ("- ## a\n  `   b`", "• ━━ a\n   b"),
            ("`a`\n`   b`", "a\n   b"),
            ("a\n2.\nb\n#c\nd", "a\n2.\nb\n#c\nd"),
            ("## a  \n~~~\n# b  \nc\n~~~", "━━ a\n\n\n# b  \nc"),
            ("a `b\n``` c` d\ne", "a b ``` c d\ne"),
            ("a ```b\nc\n---\nd```", "━━ a ```b\nc\n\nd```"),
            ("a ```b\nc\n> d\n> e```", "a ```b\nc\n\n│ d\n│ e```"),
            ("> ~~~\n> a `b\n> ~~~\n\nc\nd`", "│ a `b\n│ \n\nc\nd`"),
            ("## a ##\nb", "━━ a\n\nb"),
            ("-\n- a\n\n1.\n2. b", "• \n• a\n\n 1. \n 2. b"),
            ("+\n+ a\n\n*\n* b", "• \n• a\n\n• \n• b"),
            ("a ` b\nc\n## d ` e", "a ` b\nc\n\n━━ d ` e"),
            ("a\\\\\nb\\ \nc\\\nd\u00a0\ne", "a\\\nb\\\nc\nd\u00a0\ne"),
        )

    def test_ends_each_color(self):
        for text in ("```sh\na\n:-\n```", "```js\n`a\n:-|-\n```"):
            with self.subTest(text=text):
                codes = re.findall(r"\x1b\[([0-9;]*)m", self.lay_out(text))
                self.assertEqual(set(codes[1::2]), {"0"})

    def test_leaves_nothing_out(self):
        self.assert_plain(
            ("costs $5, `$HOME` and $$x$$", "costs $5, $HOME and $$x$$"),
            (r"\\$5, \\$6 and \$7 $8", r"\$5, \$6 and $7 $8"),
            ("Text\n\n:tada: New", "Text\n\n:tada: New"),
            ("Text\n:\n:---\n: x\n:-| y", "Text\n:\n:---\n: x\n:-| y"),
            ("```sh\necho $A $B\n:q\n```", "echo $A $B\n:q"),
            ("    [test]: https://tool.example", "[test]: https://tool.example"),
            ("Text[^1]\n\n[^1]: a\nb", "Text[^1]\n\n[^1]: a\nb"),
            (
                "Text[^1]\n\n- [^1]: a\n1. [^1]: b",
                "Text[^1]\n\n• [^1]: a\n\n 1. [^1]: b",
            ),
            # These are not tables.
            ("One\n:-|:-\ntwo", "One\n:-|:-\ntwo"),
            ("One\n\n:--|--", "One\n\n:--|--"),
            ("One|b\n:-| two", "One|b\n:-| two"),
            ("One\n:-\ntwo", "One\n:-\ntwo"),
            ("a|b\n:-|:\nc", "a|b\n:-|:\nc"),
            ("a|b\n:-|--:--\nc", "a|b\n:-|--:--\nc"),
            ("One\n:-|\ntwo", "One\n:-|\ntwo"),
            ("a|b\n:-|-|-\nc", "a|b\n:-|-|-\nc"),
            (r"a\|b" "\n:-|-\nc", "a|b\n:-|-\nc"),
            ("a|b\n:-| |\nc", "a|b\n:-| |\nc"),
            (r"a[^b\]c]" "\n\n" r"[^b\]c]: d" "\n\ne", "a[^b]c]\n\n[^b]c]: d\n\ne"),
        )
        self.assertRegex(self.plain("---\nOne\n\n---\nTwo"), r"═\n\nOne\n\n═+\n\nTwo$")
        for line in ("---", "***", "___", "* * *", "- - -  "):
            with self.subTest(line=line):
                self.assertRegex(self.plain(f"a\n\n{line}\nb"), r"^a\n\n═+\n\nb$")
        shown = self.lay_out("Text[^1]\n\n[^1]: ~~a~~ [b](https://tool.example/)")
        self.assertRegex(shown, r"\x1b\[9m ?a\x1b\[0m")
        self.assertIn(link("https://tool.example/"), shown)

    def test_leaves_alone_what_is_between_two_signs(self):
        self.assert_plain(
            ("~~~\n$a*b$\n~~~", "$a*b$"),
            ("    $a*b$", "$a*b$"),
            ("<pre>$a*b$</pre>", "<pre>$a*b$</pre>"),
        )
        shown = self.lay_out("<https://a.example/$b.c$> [$](https://a.example/d) $")
        self.assertIn(link("https://a.example/$b.c$"), shown)
        self.assertIn(link("https://a.example/d"), shown)

    def test_keeps_the_addresses(self):
        address = "https://a.example/*b*/__init__.py"
        self.assert_plain(
            (address, address),
            (f"`{address}`", address),
            (f"**{address}**, *b*", f"{address}, b"),
            ("https://a.example?b=*c*&d", "https://a.example?b=*c*&d"),
            ("**[a](https://a.example/b)**、*c*", "a、c"),
            ("<https://$a$", "<https://$a$"),
            ("<https://$A.example/$b>", "https://$A.example/$b"),
            ("https://a.example/*b*/(c)/*d*/e", "https://a.example/*b*/(c)/*d*/e"),
            ("https://a.example/?b[]=__c__&d", "https://a.example/?b[]=__c__&d"),
            ("https://a.example/b(c/*d*/e(f))", "https://a.example/b(c/*d*/e(f))"),
            ("https://a.example/(b(c)d)/_e_/", "https://a.example/(b(c)d)/_e_/"),
            (
                "https://a.example/((_b_))/_c_/)/_d_/",
                "https://a.example/((_b_))/_c_/)/_d_/",
            ),
            (
                "https://a.example(https://b.example/_c_/d)",
                "https://a.example(https://b.example/_c_/d)",
            ),
            ("HTTPS://a.example/_b_/", "HTTPS://a.example/_b_/"),
            ("**(https://a.example/_b_/c)** *d*", "(https://a.example/_b_/c) d"),
            ("(https://a.example/(_b_))", "(https://a.example/(_b_))"),
            (
                "[a](https://a.example/)https://b.example/_c_/",
                "ahttps://b.example/_c_/",
            ),
            ("[a](https://a.example/(b)/_c_/ d)", "[a](https://a.example/(b)/_c_/ d)"),
            (r"[a](https://a.example/\)/_b_/ c)", "[a](https://a.example/)/_b_/ c)"),
            ("[a](https://a.example/_b_/ c)", "[a](https://a.example/_b_/ c)"),
            (f"{address}]{address}", f"{address}]{address}"),
            ("https://a_b.example/c)**d**.", "https://a_b.example/c)d."),
            ("https://a_b.c.example/_d_/", "https://a_b.c.example/_d_/"),
            (r"https://a\_b.example/**c**.", "https://a_b.example/c."),
            (r"https://a_b\.c.example/_d_/", "https://a_b.c.example/_d_/"),
            (
                f"https://{'a.' * 10}b_.example/_c_/",
                f"https://{'a.' * 10}b_.example/_c_/",
            ),
            ("https://\U0001f34e.example/_b_/c", "https://\U0001f34e.example/_b_/c"),
            ("https://a.example/_b_/\u3000_c_/d", "https://a.example/_b_/\u3000_c_/d"),
            (
                "\u0130https://a.example/_b_/ http\u017f://a.example/_c_/",
                "\u0130https://a.example/_b_/ http\u017f://a.example/c/",
            ),
            (r"[a](https://a.example/a\(b)**c**", "ac"),
            ("[a](https://a_b.example/?c=https://d.example/)**e**.", "ae."),
            ("[a](https://a.example/b]https://c.example/d)*e*.", "ae."),
            ("https://./_b_ https://-a/_b_", "https://./b https://-a/b"),
            ("`https://a.example/b`_c_", "https://a.example/bc"),
            (
                "https://a.example/b<i>*c* https://a.example>_d_",
                "https://a.example/b<i>c https://a.example>_d_",
            ),
            ("**<https://a.example/b** c", "<https://a.example/b c"),
            ("https://$a/)*b*", "https://$a/)b"),
            (
                f"**https://a.example/b**&{'c' * 45};",
                f"https://a.example/b&{'c' * 45};",
            ),
            ("**https://a.example/b**&; c", "**https://a.example/b**&; c"),
            ("**https://a.example/b**c; d", "**https://a.example/b**c; d"),
            ("[a]( https://a.example/b)*c*", "ac"),
            ("[a](https://a.example) b/c *d*", "a b/c d"),
            ("<https://a.example/b>*c*", "https://a.example/bc"),
            ("(**https://a.example/b**)", "(https://a.example/b)"),
            ("_https://a.example/(b_)", "_https://a.example/(b_)"),
            ("(_https://a.example/(b_))", "(_https://a.example/(b_))"),
            ("https://a.example/b(_c_)", "https://a.example/b(_c_)"),
            ("https://?a=*b*&c https:///_d_/", "https://?a=b&c https:///d/"),
            ("ahttps://a.example/_b_/", "ahttps://a.example/b/"),
            ("**https://a.example/b**&\u212a;", "**https://a.example/b**&\u212a;"),
            ("https://a.example/(b/*c*/d", "https://a.example/(b/*c*/d"),
            ("https://a.example/[b/*c*/d", "https://a.example/[b/*c*/d"),
            ("https://a(b)[c].example/_d_/", "https://a(b)[c].example/_d_/"),
            ("**https://a.example/b()**; *c*", "https://a.example/b(); c"),
            ("**https://a.example/b**&gt;&amp;. *c*", "https://a.example/b>&. c"),
            ("(https://a.example/b_c_)**d** *e*", "(https://a.example/b_c_)**d** e"),
            (r"https://a.example/b\_c\*", "https://a.example/b_c*"),
            (r"https://a.example/b\.c\~/_d_/", "https://a.example/b.c~/_d_/"),
            ("[a]:\n\nhttps://b.example/_c_/$d$", "[a]:\n\nhttps://b.example/_c_/$d$"),
            ("[a]( https://$b$ c)", "[a]( https://$b$ c)"),
            (r"\<https://$a$>", "<https://$a$>"),
        )
        shown = self.lay_out(f"[**{address}**]({address})")
        self.assertIn(link(address), shown)
        self.assertRegex(shown, rf"\x1b\[1m(\x1b\[\d+m)*{re.escape(address)}\x1b")
        for text, target in (
            ("[a](https://a_b.example/c_d)", "https://a_b.example/c_d"),
            ("<https://a_b.example/c_d>", "https://a_b.example/c_d"),
            ("[a](https://b_c:d@a_b.example/c_d)", "https://b_c:d@a_b.example/c_d"),
            ("[a]\n\n[a]: https://*.example/c", "https://*.example/c"),
            (r"[a](https://a.example/b\_c)", "https://a.example/b_c"),
            ("[https://a.example](https://a_b.example/c)", "https://a_b.example/c"),
            (r"[https://a.example](https://a.example/\_b)", "https://a.example/_b"),
            ("[a](https://xn--qc2d.example/$)", "https://xn--qc2d.example/$"),
            ("[a](https://a.example~_b_/_c_)", "https://a.example~_b_/_c_"),
            ("<https://a.example~_b_/_c_>", "https://a.example~_b_/_c_"),
            ("[a](https://a.example&#95;_b_/_c_)", "https://a.example__b_/_c_"),
            ("[a](https://a.example#_b_)", "https://a.example/#_b_"),
            ("[a](https://a.example*b*)", "https://a.example*b*/"),
            ("[a](<HTTPS://a.example/$b>)", "https://a.example/$b"),
        ):
            with self.subTest(text=text):
                self.assertIn(link(target), self.lay_out(text))

    def test_starts_a_table_only_where_mdcat_does(self):
        table = "A|B\n:-|-:\nc|d"
        for start in ("a", "- a", "~~~"):
            with self.subTest(start=start):
                shown = self.plain(f"{start}\n{table}")
                self.assertRegex(shown, r"A\|B\s+:-\|-:\s+c\|d")
        self.assertRegex(self.plain("> a\n> A|B\n> :-|-"), r"A\|B\n│ :-\|-$")
        for start in (
            "## a",
            "##",
            "a\n===",
            "***",
            "<!-- a -->",
            "<pre>a</pre>",
            "[a]:\n  /b",
            "    a",
        ):
            with self.subTest(start=start):
                self.assertRegex(self.plain(f"b\n\n{start}\n{table}"), "─\n A  B \n─")
        for text in ("- a\n- A|B\n  :-|-", "a\n> A|B\n> :-|-", "a -> b\n> A|B\n> :-|-"):
            with self.subTest(text=text):
                self.assertRegex(self.plain(text), r"─\n[ │]+A  B \n[ │]+─")

    def test_does_not_break_a_line_after_a_sign(self):
        for text in ("Word word `$HOME`", "Word word $HOME"):
            with self.subTest(text=text):
                shown = re.sub(r"\x1b\[[0-9;]*m", "", self.lay_out(text, 12))
                self.assertEqual(shown, "Word word\n$HOME")

    def test_keeps_what_the_stand_ins_are_taken_from(self):
        # Also when they are written in another way.
        text = "\U00011660 &#x11661; %F0%91%99%A2 $1 &#27;\n: a"
        self.assertEqual(self.plain(text), text.replace("&#x11661;", "\U00011661"))
        self.assert_plain((r"a%F0\%91%99%A0 $1", "a%F0%91%99%A0 $1"))

    def test_keeps_a_sign_in_the_head_of_a_table(self):
        shown = self.plain("a\n\n:b:|c\n:-|-\nd|e")
        self.assertRegex(shown, r"─\n +:b: +c *\n─+\n +d +e *\n─")

    def test_marks_words_next_to_a_sign(self):
        self.assert_plain(("$_a_ :_b_\n\n:_c_", "$a :b\n\n:c"))

    def test_keeps_tables(self):
        for text in (
            "One|Two\n:-:|---\n$1|$2",
            "One|Two\n|:--|--:|\n$1|$2",
            "|One|Two| \n:- | -:\n$1|$2",
            "|One|Two|\n:-|-| \n$1|$2",
            "One|Two\n---|:-:\n$1|$2",
            "> One|Two\n> :-|-\n> $1|$2",
            "1. |One|Two|\n   :-|-\n   $1|$2",
        ):
            with self.subTest(text=text):
                self.assertRegex(
                    self.plain(text),
                    r"─\n[ │]+One +Two *\n[ │]*─+\n[ │]+\$1 +\$2 *\n[ │]*─",
                )
        shown = self.plain("One|Two\n:-|-\n|https://a.example/b|*c*|")
        self.assertRegex(shown, r"\n +https://a\.example/b +c *\n")
        for head, cells in (
            ("a||", "a"),
            ("||b", " +b"),
            (r"a|\*", r"a +\*"),
            (r"a\\|b|c", r"a\|b +c"),
            (r"\||b", r"\| +b"),
            (r"a|\|", r"a +\|"),
        ):
            with self.subTest(head=head):
                shown = self.plain(f"{head}\n:-|-\nc|d")
                self.assertRegex(shown, rf"─\n {cells} *\n─+\n +c +d *\n─")

    def test_hides_only_the_comments_in_front(self):
        self.assert_plain(
            ("<!-- made by\na tool -->\n\n<!-- x -->\nNotes", "Notes"),
            ("<!-- a -->\n\n    code\n    more", "code\nmore"),
            ("<!-- a --> b\nc\n-->\nd", "<!-- a --> b\n\nc\n-->\nd"),
            ("  <!-- a -->\n\nNotes", "Notes"),
            ("<!-- a -->\n<!-- b -->", "(no text)"),
            (
                "<!-- a --!>\nNotes\n<!-- b -->\nc",
                "<!-- a --!>\nNotes\n<!-- b -->\n\nc",
            ),
            ("a\n\n<!-- b -->\nc", "a\n\n<!-- b -->\n\nc"),
        )
        self.assertIn("Notes", self.plain("<!-->\nNotes\n<!-- a -->\nb"))

    def test_shows_control_characters_as_they_are_written(self):
        text = "a&#27;[8mb &#x1B;]0;c&#7; &#155;d &#8238; &#0; &#10; &lrm; `&#27;`"
        self.assertEqual(self.plain(text), text.replace("`", ""))
        self.assertEqual(self.plain("&#169; &lt;a&gt; &#9999999;"), "© <a> \ufffd")
        self.assertEqual(self.plain(r"a\&#27; \\&#27;"), r"a&#27; \&#27;")
        number = f"&#{'1' * 5000};"
        self.assertEqual(self.plain(number), number)

    def test_links_each_line(self):
        page = link("https://tool.example/")
        shown = self.lay_out("[one two three four five](https://tool.example/)", 12)
        lines = shown.split("\n")
        self.assertGreater(len(lines), 2)
        for line in lines:
            self.assertRegex(line, f"^{re.escape(page)}.*{re.escape(NO_LINK)}$")

    def test_does_not_load_local_files(self):
        shown = self.lay_out("[a](docs/a.md) ![b](/etc/hosts)")
        self.assertNotIn("/", shown.replace(NO_LINK, ""))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Whoever opens this waits.
        os.mkfifo(folder / "a.png")
        shown = self.lay_out(f"![b]({folder}/a.png)", MDCAT_IMAGE_PROTOCOL="kitty")
        self.assertIn("b", shown)

    def test_takes_over_only_the_theme(self):
        dark, light = (
            self.lay_out("`a--b`", MDCAT_THEME=theme) for theme in ("dark", "light")
        )
        self.assertNotEqual(dark, light)
        config = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (config / "mdcat").mkdir()
        settings = "[defaults]\nsmart_punctuation = true\nmargin = true\n"
        (config / "mdcat/config.toml").write_text(settings)
        self.assertEqual(self.lay_out("a --b", XDG_CONFIG_HOME=str(config)), "a --b")


if __name__ == "__main__":
    unittest.main()
