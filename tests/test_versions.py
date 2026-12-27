import unittest

from bumpnotes.versions import sort_key


class SortKeyTest(unittest.TestCase):
    def test_orders_versions(self):
        for older, newer in (
            ("3.9", "3.10"),
            ("3.01", "3.2"),
            ("3.8", "3.8a"),
            ("3.8a", "3.8b"),
            ("3.8", "3.8b-1"),
            ("1.0-a.1", "1.0"),
            ("1.0", "1.0+b.1"),
            ("1.0", "1.0+rc1"),
            ("1.0-rc1+2", "1.0"),
            ("3.8a", "3.9"),
            ("3.8", "3.8.1"),
            ("7.1.2-9", "7.1.2-38"),
            ("1.0-beta.2", "1.0"),
            ("1.0-Beta", "1.0-rc1"),
            ("1.0b1", "1.0"),
            ("1.0-next.1", "1.0"),
            ("1.0-EAP", "1.0"),
            ("1.0-milestone-2", "1.0"),
            ("1.0a2", "1.0b1"),
            ("0.9", "v1.0"),
            ("4.103.0,249122", "4.104.0,1"),
            ("2026.2.2.10,rabbit2", "2026.2.2.10,rabbit2-patch2"),
            ("", "1"),
        ):
            with self.subTest(older=older, newer=newer):
                self.assertLess(sort_key(older), sort_key(newer))

    def test_ignores_a_leading_v(self):
        self.assertEqual(sort_key("v1.2"), sort_key("1.2"))


if __name__ == "__main__":
    unittest.main()
