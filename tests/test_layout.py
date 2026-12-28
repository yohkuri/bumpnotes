"""Lay out Markdown as bumpnotes fetch does."""

import os
import re
import signal
import time
import unittest
from unittest import mock

from support import ReleasesTest, release

from bumpnotes import layout

SECONDS = layout.SECONDS


def title(text):
    return f"\x1b[1;7m{text}\x1b[0m"


class FetchTest(ReleasesTest):
    def test_lays_out_each_release(self):
        self.update("formula:tool", "1", "3")
        self.publish([release("3", "~~~\nNew"), release("2", "- Old"), release("1")])
        self.pick()
        parts = [
            title("━━ 1  formula:tool  1 → 3")
            + "\n   2 releases  https://github.example/3",
            title("── 3  2026-01-02"),
            "New",
            title("── 2  2026-01-02"),
            "\x1b[1m • \x1b[0mOld",
        ]
        self.assertEqual(self.fetch(1).stdout, "\n\n".join(parts) + "\n")

    def test_leaves_the_end_to_the_parser(self):
        # Without the last character, it would be a heading.
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "a\r\n---\x1f\r\n"), release("1")])
        self.pick()
        self.assertTrue(self.fetch(1).stdout.endswith("\n\na\n---\n"))

    def test_leaves_the_text_alone_elsewhere(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "\n \n    code\n&#27; $"), release("1")])
        shown = self.fetch(1).stdout
        self.assertIn("── 2  2026-01-02\n    code\n&#27; $\n", shown)
        self.assertNotIn("\x1b", shown)


def burn(seconds):
    end = time.process_time() + seconds
    while time.process_time() < end:
        pass


class LayoutTest(unittest.TestCase):
    def setUp(self):
        # What takes too long has to fail, and not to end early. What does not has to
        # pass on a slow computer as well.
        self.enterContext(mock.patch.object(layout, "SECONDS", 60))
        self.enterContext(mock.patch.dict(os.environ))
        # Rich takes over how wide characters are from the second one.
        for name in ("NO_COLOR", "UNICODE_VERSION"):
            os.environ.pop(name, None)

    def lay_out(self, text, width=80):
        shown = layout.lay_out([("Title", text)], width)
        return shown.partition("\n\n")[2].removesuffix("\n")

    def plain(self, text, width=80):
        """Give the text without the colors and the links."""
        return re.sub(
            r"\x1b\[[0-9;]*m|\x1b\]8;.*?\x1b\\", "", self.lay_out(text, width)
        )

    def links(self, text, width=80):
        return re.findall(r"\x1b\]8;[^;]*;([^\x1b]+)\x1b\\", self.lay_out(text, width))

    def test_shows_what_github_does(self):
        for text, shown in (
            ("One\nTwo\n\n- a\n  b\n- c", "One\nTwo\n\n • a\n   b\n • c"),
            ("costs $5, `$HOME` and $$x$$", "costs $5, $HOME and $$x$$"),
            ("Text\n\n:tada: New [red]a[/red]", "Text\n\n:tada: New [red]a[/red]"),
            ("---\nOne", "-" * 80 + "\n\nOne"),
            ("```sh\n$A \\\n\n  b\n```\nc", "$A \\\n\n  b\n\nc"),
            ("    a\n      b", "a\n  b"),
            ("# a\n\n## b ~~c~~", "a\n\nb c"),
            ("a <b>*c*</b>", "a <b>c</b>"),
            ("<pre>\n# a\n- *b*\n</pre>\n\n*c*", "<pre>\n# a\n- *b*\n</pre>\n\nc"),
            ("a\n~~~\n\nb\n\n\n~~~\nc", "a\n\n\nb\n\n\n\nc"),
            ("~a~ ~~~b~~~ ~/c", "a ~~~b~~~ ~/c"),
            ("a[^1]\n\n[^1]: b", "a[^1]\n\n[^1]: b"),
            ("[a]\n\n[a]: /b", "a"),
            # The sign is removed, but was there for GitHub.
            ("-\u200e--\nOne", "---\nOne"),
            ("<!-- a\nb -->\n\nNotes", "Notes"),
            ("<!-- a -->", "(no text)"),
            ("<!-- a -->\n  ", "(no text)"),
            ("a\n|b|c|\n|-|-|\n|d|e|", "a\n\nb  c\n────\nd  e"),
            ("[a]:\nb|c\n-|-\nd|e", "[a]:\n\nb  c\n────\nd  e"),
            ("[a]:\n<div>", "[a]:\n\n<div>"),
            ("[a]:\n>b", "[a]:\n\n▌ b"),
            ("- > c\n>b", " • ▌ c\n\n▌ b"),
            (">b\n-|-\n-|-", "▌ b\n▌ -|-\n▌ -|-"),
            ("```make\na:\n\tb\tc\n```", "a:\n    b   c"),
            ("```terraform\na = <<B\nc\nB\n```", "a = <<B\nc\nB"),
            ("a\n> b\n<div>\n*c*", "a\n\n▌ b\n\n<div>\n*c*"),
            ("a\n<div>\n*b*", "a\n\n<div>\n*b*"),
            ("- a\n> b", " • a\n\n▌ b"),
            ("<!a *b*>", "<!a b>"),
            ("a <!b *c*> <!B *c*> <!B*c*>", "a <!b c> <!B *c*> <!Bc>"),
            ("<!A*b*>", "<!A*b*>"),
            # The byte order mark is not a part of the text.
            ("\ufeff# *a*", "a"),
            ("\ufeff<!-- a -->\n\nb", "b"),
            # Only whole comments are left out, and nothing with them.
            ("<!-- a -->\n    [b]: --c\nd", "[b]: --c\n\nd"),
            ("  <!-- a -->\nb", "b"),
            ("<!-- a -->\n<!-- b -->", "(no text)"),
            ("<!-->\n*a*\n<!-- b -->\nc", "<!-->\n\na\n\n<!-- b -->\n\nc"),
            (
                "<!-- a --!>\n*b*\n<!-- c -->\nd",
                "<!-- a --!>\n*b*\n<!-- c -->\n\nd",
            ),
            ("a|b\n:---:|---\nc|d", "a  b\n────\nc  d"),
            ("a\n:b:|c\n:-|:-\nd|e", "a\n\n:b:  c\n──────\nd    e"),
            ("a\n\\||b\\\\|c\n:-|-\nd|e", "a\n\n|  b|c\n──────\nd  e"),
            ("a\n:-| b\n\nc\n:-|:-\nd", "a\n:-| b\n\nc\n:-|:-\nd"),
            ("<pre>a</pre>\nb|c\n-|-\nd|e", "<pre>a</pre>\n\nb  c\n────\nd  e"),
            ("\\\\$5 $a\\_b$ \U00100024", "\\$5 $a_b$ \U00100024"),
            ("a\\&#8238;b", "a&#8238;b"),
            ("a\nb\n---", "a\nb"),
            ("a\\\\\nb\\ \nc\xa0\nd", "a\\\nb\\\nc\xa0\nd"),
            ("a `b\nc` ```d\ne```", "a b c d e"),
            ("a `b\n2. # c\nd` e", "a b 2. # c d e"),
            ("```sh\n`\n```\na\nb `c`", "`\n\na\nb c"),
            ("a\n```sh\n\nb\n\n```\nc", "a\n\n\nb\n\n\nc"),
            ("- [^1]: a **b**\n      c", " • [^1]: a b\n   c"),
            ("> ## a\n> b", "▌ a\n▌ b"),
            ("> - ## a\n>   b\n>   ` c`", "▌  • a\n▌    b\n▌     c"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.plain(text), shown)

    def test_does_not_depend_on_the_width_of_a_wide_terminal(self):
        self.assertEqual(self.plain("---", 300), "-" * layout.WIDEST)

    def test_uses_only_the_colors_of_the_terminal(self):
        self.assertEqual(self.lay_out("a `b`"), "a \x1b[36mb\x1b[0m")
        shown = self.lay_out("```py\ndef a(): return 'b'  # c\n```")
        self.assertIn("\x1b[", shown)
        self.assertNotRegex(shown, r"\x1b\[[0-9;]*[34]8;")
        for name in (" py", "\tpy a", "py\ta"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.lay_out(f"```{name}\ndef a(): return 'b'  # c\n```"), shown
                )

    def test_does_not_depend_on_the_environment(self):
        text = "a `b`\n\n---"
        shown = self.lay_out(text, 35)
        for name, value in (
            ("TERM", "dumb"),
            ("TERM", "unknown"),
            ("LINES", "²"),
            ("COLUMNS", "9"),
        ):
            with self.subTest(name=name), mock.patch.dict(os.environ, {name: value}):
                self.assertEqual(self.lay_out(text, 35), shown)
        with mock.patch.dict(os.environ, NO_COLOR="1"):
            self.assertEqual(self.lay_out("**a** `b`"), "\x1b[1ma\x1b[0m b")

    def test_breaks_lines_between_wide_characters(self):
        for text, shown in (
            ("🔧 " + "日" * 12, "🔧 日日日\n日日日日日\n日日日日"),
            ("日本語の、「一」と", "日本語の、\n「一」と"),
            ("日本 name 日本日本", "日本 name\n日本日本"),
            ("日本 " + "a" * 23 + " 日本", "日本\naaaaaaaaaa\naaaaaaaaaa\naaa 日本"),
            ("日本語日本、日", "日本語日\n本、日"),
            ("日本語日「日", "日本語日\n「日"),
            ("日本語日本 日", "日本語日本\n日"),
            ("日\n\n" + "a" * 12 + "日", "日\n\naaaaaaaaaa\naa日"),
            ("## 日本語日本語", "日本語日本\n語"),
            ("- 日本語日本語\n  日", " • 日本語\n   日本語\n   日"),
            ("日日日日日\n\n日", "日日日日日\n\n日"),
            ("ああああか\u3099、次", "ああああ\nか\u3099、次"),
            ("123456789ｶﾞ次", "123456789\nｶﾞ次"),
            ("1234567890、日", "123456789\n0、日"),
            ("123456789(日)", "123456789\n(日)"),
            ("😀" * 6 + "日本、テスト", "😀😀😀😀😀\n😀日本、テ\nスト"),
            ("a\t日本語", "a       日\n本語"),
            ("12345678（API）", "12345678\n（API）"),
            ("abcd（ijklmn）", "abcd\n（ijklmn）"),
            ("123456789(ab日", "123456789\n(ab日"),
            ("12345678」）次", "1234567\n8」）次"),
            ("日日日日“中文”", "日日日日\n“中文”"),
            ("日日日日日｡次", "日日日日\n日｡次"),
            ("12345678👩\u200d💻、次", "12345678\n👩\u200d💻、次"),
            ("123456789e\u0301、次", "123456789\ne\u0301、次"),
            ("12345678日\u0301b", "12345678日\u0301\nb"),
            ("123456789🇯🇵日本", "123456789\n🇯🇵日本"),
            # A space is where a line can end, also behind a bracket.
            ("ああああ「 次", "ああああ「\n次"),
            ("a ${{ b.cdef }}", "a ${{\nb.cdef }}"),
            ("12345678 ${{ x }}", "12345678\n${{ x }}"),
            ("12345678日\u1ab0\u1dc0\ufe20b", "12345678日\u1ab0\u1dc0\ufe20\nb"),
            ("a ( 1234567890", "a (\n1234567890"),
            ("a bcdef ${{", "a bcdef\n${{"),
            ("ab cdefghi(\nj", "ab\ncdefghi(\nj"),
            ("12345678〖語〗", "12345678\n〖語〗"),
            ("12345678日〙次", "12345678\n日〙次"),
            ("」" * 6, "」」」」」\n」"),
            ("\u200b" * 45 + "12345678901", "\u200b" * 45 + "1234567890\n1"),
            ("<pre>\n    1234567\n</pre>", "<pre>\n    123456\n7\n</pre>"),
            # These have spaces.
            ("🔧 한국어 한국어", "🔧 한국어\n한국어"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.plain(text, 10), shown)

        # The emoji are as wide as two letters, so one column is left.
        text = "😀" * 6 + "日本、テスト"
        self.assertEqual(self.plain(text, 11), "😀😀😀😀😀\n😀日本、テ\nスト")

        # A flag stays whole, also if what is behind it does not fit.
        self.assertEqual(self.plain("a ( 🇯🇵、", 3), "a (\n🇯🇵\n、")

        # Not even a character fits, or no other one can be the first.
        for text in ("日本", ",,,,"):
            with self.subTest(text=text):
                self.assertEqual("".join(self.plain(text, 1).split()), text)

    def test_links_only_to_web_pages(self):
        for text, shown, links in (
            ("[a](https://a.example/b_c)", "a", ["https://a.example/b_c"]),
            ("|a|\n|-|\n|[b](http://a.example)|", "a\n─\nb", ["http://a.example"]),
            ("[a](docs/a.md) [b](file:///c)", "a [b](file:///c)", []),
            ("![a](https://a.example/b.png)", "a", ["https://a.example/b.png"]),
            ("![](b.png)", "image", []),
            (
                "[![a](https://a.example/b)](https://c.example)",
                "a",
                ["https://c.example"],
            ),
            ("[](https://a.example)", "https://a.example", ["https://a.example"]),
            (
                "[ ](https://a.example)",
                " https://a.example",
                ["https://a.example"] * 2,
            ),
            (
                "[&#8203;](https://a.example)",
                "\u200bhttps://a.example",
                ["https://a.example"] * 2,
            ),
            (
                "[<https://a.example>](https://b.example)",
                "https://a.example https://b.example",
                ["https://a.example", "https://b.example"],
            ),
            ("*a*\n\n[](#b)", "a", []),
            ("![\u200b](a.png)", "image", []),
            ("![&#8205;a](b.png)", "\u200da", []),
            ("[a](https://É.example/%zz)", "a", ["https://%C3%89.example/%zz"]),
            ("[![a\u202eb](c.png)](https://d.example)", "ab", ["https://d.example"]),
            ("[![\u200e](a.png)](https://b.example)", "image", ["https://b.example"]),
            ("a![ b ](c.png)d", "a b d", []),
            ("![a ![**b** &amp;](c) d](e)", "a b & d", []),
            ("[a]( https://a.example/b 'c')", "a", ["https://a.example/b"]),
            ("![**a** &amp; `b`\nc](d.png)", "a & b c", []),
            # An address in a description is not a link, but the next one is.
            ("![www.a/*b*/&amp;c](d.png)", "www.a/b/&c", []),
            (
                "![![a](b) https://a.example/_b_/](c.png) www.d",
                "a https://a.example/b/ www.d",
                ["http://www.d"],
            ),
            # GitHub takes these although a bracket is not closed.
            ("[a](https://a.example/b(c 'd')", "a", ["https://a.example/b(c"]),
            ("[a]\n\n[a]: https://a.example/(b", "a", ["https://a.example/(b"]),
            ("[a]() [b](<c", "a [b](<c", []),
            ("[a](https://a.example/(b&amp;c )", "a", ["https://a.example/(b&c"]),
            ("[a](<b )", "[a](<b )", []),
            (f"[a]({'(' * 32}b )", "a", []),
            (f"[a]({'(' * 33}b )", f"[a]({'(' * 33}b )", []),
            (f"[a]({'(b)' * 33}(c )", "a", []),
            (f"[a]({'\\(' * 33}(c )", "a", []),
            (f"[a]({'(b)' * 9}{'(' * 33}c )", f"[a]({'(b)' * 9}{'(' * 33}c )", []),
            (
                "[a](https://xn--_-7e0j@xn--_-7e0j.example/%F4%80%80%A4/$b)",
                "a",
                ["https://xn--_-7e0j@xn--_-7e0j.example/%F4%80%80%A4/$b"],
            ),
            (
                "<https://$A.example/$b.c$>",
                "https://$A.example/$b.c$",
                ["https://$A.example/$b.c$"],
            ),
            (
                "[$](https://a.example) [$](https://b.example)",
                "$ $",
                ["https://a.example", "https://b.example"],
            ),
            # The text next to an address keeps its own signs.
            ("[a](https://a.example/b\\(c)**d**", "ad", ["https://a.example/b(c"]),
            (
                "[a](https://a_b.example/?c=https://d.example/)**e**.",
                "ae.",
                ["https://a_b.example/?c=https://d.example/"],
            ),
            (
                "[a](https://b.example/a]https://c.example/d)*e*.",
                "ae.",
                ["https://b.example/a%5Dhttps://c.example/d"],
            ),
            (
                "[a](https://a.example/)https://b.example/__c__.py",
                "ahttps://b.example/__c__.py",
                ["https://a.example/", "https://b.example/__c__.py"],
            ),
            (
                "[a](https://a.example/_b_ c)",
                "[a](https://a.example/_b_ c)",
                ["https://a.example/_b"],
            ),
            (
                "**https://a.example/b()**;",
                "https://a.example/b();",
                ["https://a.example/b()"],
            ),
            (
                "**https://a.example/b**&\u212a;",
                "**https://a.example/b**&\u212a;",
                ["https://a.example/b**&%E2%84%AA"],
            ),
            (
                f"**https://a.example/b**&{'c' * 40};",
                f"https://a.example/b&{'c' * 40};",
                ["https://a.example/b"],
            ),
            (
                "https://a_b\\.c.example/_d_/",
                "https://a_b\\.c.example/_d_/",
                ["https://a_b%5C.c.example/_d_/"],
            ),
            (
                "https://🍎.example/_b_/ https://£.example",
                "https://🍎.example/_b_/ https://£.example",
                ["https://%F0%9F%8D%8E.example/_b_/", "https://%C2%A3.example"],
            ),
            # Without a server, or with another letter in the scheme, it is none.
            ("https://?a=*b* https:///_c_/d", "https://?a=b https:///c/d", []),
            (
                "\u0130https://a.example/_b_/ http\u017f://a.example/_b_/",
                "\u0130https://a.example/_b_/ http\u017f://a.example/b/",
                ["https://a.example/_b_/"],
            ),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.plain(text), shown)
                self.assertEqual(self.links(text), links)
        text = "[<https://a.example> b](https://b.example) c"
        self.assertRegex(self.lay_out(text), r"b\x1b\[0m\x1b\]8;;\x1b\\ c$")
        links = self.links("[one two three four](https://a.example)", 8)
        self.assertEqual(links, ["https://a.example"] * 3)

    def test_links_addresses_in_the_text(self):
        for address in (
            "https://a.example/*b*/__init__.py",
            "https://a.example/%E6%97%A5?a=b&c",
            "HTTP://a.example/b(c)",
        ):
            for text in (address, f"<{address}>", f"**{address}**", f"See {address}."):
                with self.subTest(text=text):
                    self.assertIn(address, self.plain(text))
                    (link,) = self.links(text)
                    self.assertEqual(link.lower(), address.lower())
        address = "https://a.example/b"
        for text in (
            f"~~{address}~~",
            f"_{address}_",
            f"{address}_ c",
            f"({address}).",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.links(text), [address])
        # GitHub looks for the end like this, and for a server.
        for text, links in (
            ("https://a.example/b(c(d)e)f", ["https://a.example/b(c(d)e)f"]),
            ("(https://a.example/b(c))d)", ["https://a.example/b(c))d"]),
            ("https://a.example/(b/c", ["https://a.example/(b/c"]),
            ("https://a.example/b&copy;", ["https://a.example/b"]),
            ("https://a.example/?b&amp;c;", ["https://a.example/?b&amp;c"]),
            ("-https://a.example/b_", ["https://a.example/b"]),
            ("_https://a.example_", ["https://a.example"]),
            ("https://a.example/b[]=c]d", ["https://a.example/b%5B%5D=c%5Dd"]),
            ("https://a.example/b<i>", ["https://a.example/b"]),
            ("ahttps://a.example https:/b", []),
            ("\\https://a.example/_b_/", ["https://a.example/_b_/"]),
            ("https://a_b.example https://-a.example", []),
            ("https://、 https://「a.example」 https://\u3000a", []),
            ("https://É.example/b", ["https://%C3%89.example/b"]),
            ("https://é_b.example", ["https://%C3%A9_b.example"]),
            ("https://aé.b_c.example", ["https://a%C3%A9.b_c.example"]),
            ("https://a\\_b.example", []),
            ("https://a.example/\u3000_b_", ["https://a.example/%E3%80%80_b"]),
            ("https://a.example/100%", ["https://a.example/100%"]),
            ("https://a.b(c):99/d", ["https://a.b(c):99/d"]),
            (f"https://a.{'b' * 300}/c", [f"https://a.{'b' * 300}/c"] * 4),
            (
                f"https://a_b.{'abc.' * 75}example/path",
                [f"https://a_b.{'abc.' * 75}example/path"] * 5,
            ),
            ("<a id='b' /> https://a.example", ["https://a.example"]),
            ("</a> https://a.example/_b_/", ["https://a.example/_b_/"]),
            ("[b: https://a.example]", []),
            ("https://a.example/b\x0cc", ["https://a.example/b%0Cc"]),
            ("<https://a.example/?b&amp;c=&#100;>", ["https://a.example/?b&c=d"]),
            ("b www.a.example/_c_/.", ["http://www.a.example/_c_/"]),
            ("**www.a.example** (www.b)", ["http://www.a.example", "http://www.b"]),
            ("www.a\nwww.b c www.d", [f"http://www.{name}" for name in "abd"]),
            ("awww.b -www.c \\www.d `www.e` www.f_g.h www.", []),
            ("www.a\\_b.example", []),
            ("https://\u2028a", ["https://%E2%80%A8a"]),
            ("https://\x0ba.example", ["https://%0Ba.example"]),
            ("https://\x0ca.example", []),
            ("www.a\x0b_b.example https://a\x7f_b.example", []),
            ("\ufeffwww.a/_b_/", ["http://www.a/_b_/"]),
            ("a <!b www.c>", ["http://www.c%3E"]),
            ("<https://a/&copycat;&amp1;&b_c;>", ["https://a/&copycat;&amp1;&b_c;"]),
            ("<https://a/&#00000065;&#X00000041;>", ["https://a/AA"]),
            (
                "<https://a/&#000000065;&#x000000041;>",
                ["https://a/&#000000065;&#x000000041;"],
            ),
            ("<https://a/&#128;&#x1;&#xFDD0;>", ["https://a/%C2%80%01%EF%B7%90"]),
            (
                "<https://a/&#0;&#xD800;&#xDFFF;&#1114112;>",
                [f"https://a/{'%EF%BF%BD' * 4}"],
            ),
            ("<https://a/&#xD7FF;&#xE000;>", ["https://a/%ED%9F%BF%EE%80%80"]),
            ("<https://a/&#x10FFFF;>", ["https://a/%F4%8F%BF%BF"]),
            ("<https://a/&#xFFFD;&#x10000;>", ["https://a/%EF%BF%BD%F0%90%80%80"]),
            ("<https://a/&#xFFFE;&#65535;>", [f"https://a/{'%EF%BF%BD' * 2}"]),
            ("<https://a.example/?b&copy=c>", ["https://a.example/?b&copy=c"]),
            ("[www.a](https://b.example) [www.c", ["https://b.example"]),
            ("b https[https://a.example](https://c.example)", ["https://c.example"]),
            ("[b [c [d](e) ] ] https://a.example", ["https://a.example"]),
            ("[b] c] https://a.example", ["https://a.example"]),
            ("\\[ `[` https://a.example", ["https://a.example"]),
            ("https://a_b.c.example", ["https://a_b.c.example"]),
            (f"https://{'a.' * 10}b_.example", [f"https://{'a.' * 10}b_.example"]),
            ("(https://a.example/(b)))", ["https://a.example/(b)"]),
            ("https://a.example/b&;", ["https://a.example/b&"]),
            ("[https://a.example](https://b.example)", ["https://b.example"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.links(text), links)
        for text, shown in (
            ("https://a.example/b&copy;", "https://a.example/b©"),
            ("ftp://a.example/_b_/", "ftp://a.example/_b_/"),
            ("ahttps://a.example/_b_/", "ahttps://a.example/b/"),
            ("https://a.example/b](*c*)", "https://a.example/b](*c*)"),
            ("a www.b.example/_c_ *d*", "a www.b.example/_c_ d"),
            ("<https://a.example/?b&amp;c>", "https://a.example/?b&c"),
            ("<a&amp;b@c.example>", "<a&b@c.example>"),
            ("\\https://a.example/_b_/", "\\https://a.example/_b_/"),
            ("https://a\\_b.example", "https://a_b.example"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.plain(text), shown)
        # Each part of one that takes several lines has all of it.
        address = "https://a.example/" + "b" * 20
        self.assertEqual(self.links(address, 15), [address] * 3)
        for text in ("example.com", "a@example.com", "ftp://a.example", "//a.example"):
            with self.subTest(text=text):
                self.assertEqual(self.plain(text), text)
                self.assertEqual(self.links(text), [])

    def test_shows_nothing_that_the_terminal_would_act_on(self):
        text = "a&#27;[8m&#155;b&#8238; `&#27;` [c](https://a.example/&#27;&#7;)"
        shown = re.sub(r"\x1b\[[0-9;]*m|\x1b\]8;.*?\x1b\\", "", self.lay_out(text))
        self.assertNotRegex(shown, "[\x00-\x09\x0b-\x1f\x7f-\x9f\u202e]")
        self.assertNotRegex("".join(self.links(text)), "[^!-~]")

    def test_loses_nothing_without_space(self):
        name = "abcdefghij" * 5
        head = "|" + "x|" * 40
        for text in (
            name,
            f"`{name}`",
            f"```\n{name}\n```",
            f"- > {name}",
            f"|a|b|\n|-|-|\n|{name}|{name}|",
            f"{head}\n{'|' + '-|' * 40}\n{head}",
        ):
            with self.subTest(text=text):
                shown = self.plain(text, 30)
                self.assertEqual(
                    *(sorted(re.findall("[a-jx]", part)) for part in (text, shown))
                )
                self.assertLessEqual(max(map(len, shown.split("\n"))), 30)
        self.assertIn("x | x", self.plain(f"{head}\n{'|' + '-|' * 40}", 30))
        # It is only drawn as a table where each column has enough space.
        table = "|a|b|\n|-|-|"
        self.assertEqual(self.plain(table, 9), "a | b")
        self.assertNotIn("|", self.plain(table, 10))
        deep = "".join(f"{'  ' * level}- a\n" for level in range(12))
        self.assertEqual(self.plain(deep).count("a"), 12)

    def test_shows_what_it_cannot_lay_out_as_it_is(self):
        directives = "".join(f"{' ' * level}.. code:: rst\n\n" for level in range(300))
        for text, width in (
            ("".join(f"{'  ' * level}- a\n" for level in range(30)) + "\n*b*", 40),
            ("> " * 200 + "*a*", 100),
            ("> " * 5000 + "*a*", 100),
            ("> > > > *a*", 15),
            ("1234567. *唯*", 10),
            (f"*a* [b](https://a.example/{'c' * 3000})", 80),
            # The lexer would give the last line twice.
            ("```terraform\na = <<B\nc\n```", 80),
            # What rich adds does not make up for what it leaves out.
            ("1. *a*\n\n> > > > 1", 12),
            ("- *a*\n\n> > > > •", 12),
            ("> 1. *a*\n\n> > > > 1", 12),
            (f"{'> ' * 19}{'*a*\n' * 26000}".strip(), 80),
            (f"*a*\n```rst\n{directives}{' ' * 300}b\n```", 80),
        ):
            with self.subTest(text=text[:20]):
                self.assertEqual(self.lay_out(text, width), text)
        with mock.patch.object(layout.Console, "capture", side_effect=ValueError):
            self.assertEqual(self.lay_out("*a*"), "*a*")
        # Only that one.
        blocks = [("Title", "> > > > *a\u202e*"), ("Title", "*a*")]
        shown = layout.lay_out(blocks, 15)
        self.assertIn("\n> > > > *a*\n", shown)
        self.assertTrue(shown.endswith("\n\x1b[3ma\x1b[0m\n"), shown)
        # The parser would take too long for many quotes with many lines.
        self.assertIn("\x1b", self.lay_out(f"{'> ' * 11}*a*"))
        for text in (f"{'> ' * 12}*a*", f"{'- ' * 6}> *a*"):
            with self.subTest(text=text):
                self.assertEqual(self.lay_out(text), text)
        # This one is not in the list.
        items = "".join(f"{'  ' * level}- a\n" for level in range(6))
        self.assertTrue(self.plain(f"{items}> *b*").endswith("a\n\n▌ b"))
        # The table does not need as much.
        self.assertEqual(self.plain("|a|\n|-|\n|b|", 14), "a\n─\nb")

    def test_does_not_lay_out_too_much(self):
        for limit, texts, laid_out in (
            (12, ["*a*"], [True]),
            (2, ["*a*"], [False]),
            # What is made of them counts, each time that it is shown.
            (12, ["*a*", "*b*"], [True, False]),
            (12, ["*a*", "*a*"], [True, False]),
            (18, ["*a*", "*a*"], [True, True]),
            # So do the addresses of links.
            (100, ["[*a*](https://a.example)"], [True]),
            (40, ["[*a*](https://a.example)"], [False]),
        ):
            with (
                self.subTest(limit=limit, texts=texts),
                mock.patch.object(layout, "LIMIT", limit),
            ):
                shown = layout.lay_out([("Title", text) for text in texts], 80)
                parts = shown.removesuffix("\n").split("\n\n")[1::2]
                pairs = zip(parts, texts, strict=True)
                self.assertEqual([part != text for part, text in pairs], laid_out)
        # Those in a quote are drawn again for each one, and so are those in a table.
        for text, laid_out in (
            ("*a*\nb\nc\nd\n", True),
            ("> *a*\n> b\n", True),
            ("> > > *a*\n> > > b\n", False),
            ("- - - *a*\n      b\n", False),
            (f"*a* {'b ' * 1000}", False),
            (f"|*a*|{'b|' * 9}\n|{'-|' * 10}", False),
        ):
            with self.subTest(text=text), mock.patch.object(layout, "PARTS", 25):
                self.assertEqual("\x1b" in self.lay_out(text), laid_out)
        # Eight of these are a few more than a million characters.
        words = "word " * 25_000
        blocks = [("Title", f"*a* {number}\n{words}".strip()) for number in range(9)]
        shown = layout.lay_out(blocks, 80)
        self.assertEqual(shown.count("\n*a* "), 2)
        with mock.patch.object(layout, "LONGEST", 20):
            self.assertIn("\x1b", self.lay_out("[](https://a.example/b)"))
            for text in ("[](https://a.example/bcd)", f"*a* {'b ' * 10}".strip()):
                self.assertEqual(self.lay_out(text), text)
        # This one gets longer than that with the addresses.
        text = f"*a*\n\n{'[][b]\n' * 4200}\n[b]: https://a.example/{'c' * 42}"
        self.assertEqual(self.lay_out(text), text)
        # These rows are filled up with many cells, which are not drawn.
        table = f"{'|a' * 256}|\n{'|-' * 256}|\n{'a\n' * 256}".strip()
        text = f"{table}\n\n{table}"
        self.assertEqual(self.lay_out(text), text)
        # Nearly each letter has the whole address.
        text = f"[{'*a* b ' * 2000}](https://a.example/{'c' * 2000})"
        self.assertEqual(self.lay_out(text), text)
        # There is nothing to see of these links but their address.
        address = f"\n\n[a]: https://a.example/{'c' * 2000}"
        # Nor can it be told from this table how high it gets.
        rows = "".join(f"{'|' * number}{'日' * 7000}|\n" for number in range(1, 17))
        for text in (
            "[][a]" * 7000 + address,
            f"{'> ' * 19}{'[][a]' * 480}{address}",
            f"{'|a' * 16}|\n{'|-' * 16}|\n{rows}".strip(),
        ):
            begin = time.process_time()
            self.assertEqual(self.lay_out(text), text)
            self.assertLess(time.process_time() - begin, 5)

    def test_lays_out_a_long_text(self):
        # GitHub does not take more.
        longest = 125_000
        item = "- Fix `a --option` when it was [slow](https://a.example/123)\n"
        cells = f"{'|b' * 30}|\n"
        for texts, width in (
            ([f"*a* {'word ' * longest}"[:longest]], 80),
            ([f"*a* {number}\n\n{item * 2000}" for number in range(4)], 80),
            ([f"*a*\n\n{cells}{'|-' * 30}|\n{cells * 500}"], 80),
            ([f"{'- ' * 10}*a* {'word ' * 3000}"], 40),
            ([f"*a*\n\n{'- - - - b\n' * 12_000}"], 80),
            # With the addresses, it is nearly twice as long.
            ([f"*a*\n\n{'[][b]\n' * 4100}\n[b]: https://a.example/{'c' * 42}"], 80),
        ):
            with self.subTest(text=texts[0][:20]):
                shown = layout.lay_out([("Title", text) for text in texts], width)
                self.assertEqual(shown.count("\x1b[3ma\x1b[0m"), len(texts))
                self.assertNotIn("*a*", shown)

    def test_takes_links_up_to_a_limit(self):
        address = "https://a.example/".ljust(2083, "b")
        self.assertEqual(self.links(f"[a]({address})"), [address])
        text = f"*a* [a]({address}b)"
        self.assertEqual(self.lay_out(text), text)
        # So does one with a bracket that is not closed.
        self.assertEqual(self.plain(f"[a](({'b' * 2082} )"), "a")
        self.assertTrue(self.plain(f"[a](({'b' * 2083} )").startswith("[a]((b"))

    def test_stops_when_it_takes_too_long(self):
        # As docs/design.md says.
        self.assertEqual(SECONDS, 5)
        handler = signal.getsignal(signal.SIGPROF)
        # The parser goes through the rest for each of them, and the lexer as well.
        for text in (
            ">#\na\n" * 20_000,
            f"{'[' * 200}{'a\n' * 60_000}",
            f"{'![' * 140}{'a_ ' * 40_000}{'](b)' * 140}",
            f"```gherkin\n{' \n' * 20_000}x\n```",
        ):
            text = text.strip()
            with (
                self.subTest(text=text[:20]),
                mock.patch.object(layout, "SECONDS", 0.2),
            ):
                begin = time.process_time()
                shown = layout.lay_out([("Title", text), ("Title", "*a*")], 80)
                self.assertLess(time.process_time() - begin, 2)
                # There is no time left for the next one either.
                self.assertTrue(
                    shown.endswith(f"\n\n{text}\n\n{title('Title')}\n\n*a*\n")
                )
            self.assertEqual(self.lay_out("*a*"), "\x1b[3ma\x1b[0m")
        self.assertEqual(signal.getsignal(signal.SIGPROF), handler)
        self.assertEqual(signal.getitimer(signal.ITIMER_PROF), (0, 0))

    def test_stops_what_catches_the_first_time(self):
        class Slow:
            def __del__(self):
                # What is raised in here gets lost.
                burn(0.3)

        def lose(*_):
            Slow()
            burn(3)
            return "shown"

        def catch(*_):
            try:
                burn(3)
            except Exception:
                pass
            return "shown"

        for slow in (lose, catch):
            with (
                self.subTest(slow=slow.__name__),
                mock.patch.object(layout, "SECONDS", 0.2),
                mock.patch.object(layout, "_lay_out", side_effect=slow),
                mock.patch("sys.unraisablehook"),
            ):
                begin = time.process_time()
                self.assertEqual(self.lay_out("*a*"), "*a*")
                self.assertLess(time.process_time() - begin, 2)
                self.assertEqual(signal.getitimer(signal.ITIMER_PROF), (0, 0))

    def test_counts_the_time_of_what_fails(self):
        def fail(*_):
            burn(0.1)
            raise ValueError

        blocks = [("Title", str(number)) for number in range(20)]
        with (
            mock.patch.object(layout, "SECONDS", 0.25),
            mock.patch.object(layout, "_lay_out", side_effect=fail) as called,
        ):
            layout.lay_out(blocks, 80)
        self.assertLess(called.call_count, 5)

    def test_does_not_take_long(self):
        begin = time.process_time()
        for repeated in (
            *("*a ", "`a", "[", "- - a\n", "a\n", "|a", "<!--", "&nbsp;", "(", "a("),
            *("a", "日", "（", "、", "（ ", "🇯🇵"),
        ):
            layout.lay_out([("Title", repeated * 5000)], 80)
        layout.lay_out([("Title", f"`{' ' * 50_000}`")], 80)
        layout.lay_out([("Title", f"a{' ' * 50_000}|b\n:-|-")], 80)
        layout.lay_out([("Title", f"a\n:-{' ' * 50_000}b")], 80)
        layout.lay_out([("Title", "www.a " * 20_000)], 80)
        layout.lay_out([("Title", f"[{'www._' * 24_000}]")], 80)
        layout.lay_out([("Title", "[a](b\\(" * 17_000)], 80)
        layout.lay_out([("Title", f"{'>' * 200}{'a\n' * 60_000}")], 80)
        self.assertLess(time.process_time() - begin, 10)


if __name__ == "__main__":
    unittest.main()
