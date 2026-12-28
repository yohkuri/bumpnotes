"""Lay out Markdown as bumpnotes fetch does."""

import re
import time
import unittest
from unittest import mock

from support import ReleasesTest, release

from bumpnotes import layout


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

    def test_leaves_the_text_alone_elsewhere(self):
        self.update("formula:tool", "1", "2")
        self.publish([release("2", "\n \n    code\n&#27; $"), release("1")])
        shown = self.fetch(1).stdout
        self.assertIn("── 2  2026-01-02\n    code\n&#27; $\n", shown)
        self.assertNotIn("\x1b", shown)


class LayoutTest(unittest.TestCase):
    def lay_out(self, text, width=80):
        shown = layout.lay_out([("Title", text)], width)
        assert shown
        return shown.partition("\n\n")[2].removesuffix("\n")

    def plain(self, text, width=80):
        """Give the text without the colors and the links."""
        return re.sub(
            r"\x1b\[[0-9;]*m|\x1b\]8;.*?\x1b\\", "", self.lay_out(text, width)
        )

    def links(self, text, width=80):
        return re.findall(r"\x1b\]8;[^;]*;(.+?)\x1b\\", self.lay_out(text, width))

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
            ("<!-- a\nb -->\n\nNotes", "Notes"),
            ("<!-- a -->", "(no text)"),
            ("a\n|b|c|\n|-|-|\n|d|e|", "a\n\nb  c\n────\nd  e"),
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
            # These have spaces.
            ("🔧 한국어 한국어", "🔧 한국어\n한국어"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.plain(text, 10), shown)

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
            (f"[a](https://a.example/{'b' * 3000})", "a", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.plain(text), shown)
                self.assertEqual(self.links(text), links)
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
        deep = "".join(f"{'  ' * level}- a\n" for level in range(12))
        self.assertEqual(self.plain(deep).count("a"), 12)
        self.assertIsNone(layout.lay_out([("Title", deep)], 40))
        self.assertIsNone(layout.lay_out([("Title", "> " * 200 + "a")], 100))

    def test_does_not_lay_out_too_much(self):
        with mock.patch.object(layout, "LIMIT", 40):
            self.assertIsNotNone(layout.lay_out([("Title", "a" * 40)], 80))
            self.assertIsNone(layout.lay_out([("Title", "a" * 39), ("", "bc")], 80))
            text = "[a]: https://a.example\n\n[a] [a]"
            self.assertIsNotNone(layout.lay_out([("Title", text)], 80))
            self.assertIsNone(layout.lay_out([("Title", f"{text} [a]")], 80))

    def test_does_not_take_long(self):
        begin = time.process_time()
        for repeated in ("*a ", "`a", "[", "- - a\n", "a\n", "|a", "<!--"):
            layout.lay_out([("Title", repeated * 5000)], 80)
        self.assertLess(time.process_time() - begin, 10)


if __name__ == "__main__":
    unittest.main()
