import unittest

from hearthledger.dates import to_iso


class ToIso(unittest.TestCase):
    def test_day_first_dash(self):
        self.assertEqual(to_iso("01-11-2026"), "2026-11-01")

    def test_day_first_slash(self):
        self.assertEqual(to_iso("31/10/2026"), "2026-10-31")

    def test_two_digit_year(self):
        self.assertEqual(to_iso("05-03-26"), "2026-03-05")

    def test_month_name(self):
        self.assertEqual(to_iso("05 Mar 2026"), "2026-03-05")
        self.assertEqual(to_iso("05-Mar-2026"), "2026-03-05")
        self.assertEqual(to_iso("5 September 2026"), "2026-09-05")

    def test_already_iso(self):
        self.assertEqual(to_iso("2026-11-01"), "2026-11-01")

    def test_invalid_day_raises(self):
        with self.assertRaises(ValueError):
            to_iso("31-02-2026")

    def test_garbage_raises(self):
        with self.assertRaises(ValueError):
            to_iso("yesterday")


if __name__ == "__main__":
    unittest.main()
