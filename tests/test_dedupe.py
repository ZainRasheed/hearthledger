import unittest

from hearthledger.dedupe import assign_ordinals, make_key, normalise_narration


class Normalise(unittest.TestCase):
    def test_lowercases_collapses_and_strips_punctuation(self):
        self.assertEqual(normalise_narration("  UPI/Tea   Stall-01 , Blr "), "upi tea stall 01 blr")


class MakeKey(unittest.TestCase):
    base = dict(account_id="acc_1", tx_date="2026-11-01", amount_minor=-4000,
                balance_minor=100000, narration="UPI/Tea Stall", reference="412345678901")

    def test_same_inputs_same_key(self):
        self.assertEqual(make_key(**self.base), make_key(**self.base))

    def test_narration_formatting_does_not_matter(self):
        other = dict(self.base, narration="upi / tea   stall")
        self.assertEqual(make_key(**self.base), make_key(**other))

    def test_balance_separates_identical_same_day_rows(self):
        second = dict(self.base, balance_minor=96000)
        self.assertNotEqual(make_key(**self.base), make_key(**second))

    def test_ordinal_used_when_no_balance(self):
        a = dict(self.base, balance_minor=None, ordinal=0)
        b = dict(self.base, balance_minor=None, ordinal=1)
        self.assertNotEqual(make_key(**a), make_key(**b))

    def test_no_balance_and_no_ordinal_raises(self):
        with self.assertRaises(ValueError):
            make_key(**dict(self.base, balance_minor=None))

    def test_account_changes_key(self):
        self.assertNotEqual(make_key(**self.base), make_key(**dict(self.base, account_id="acc_2")))


class AssignOrdinals(unittest.TestCase):
    def test_numbers_identical_rows_in_order(self):
        rows = [
            {"tx_date": "2026-11-01", "amount_minor": -4000, "narration": "Tea", "reference": None},
            {"tx_date": "2026-11-01", "amount_minor": -4000, "narration": "TEA", "reference": None},
            {"tx_date": "2026-11-01", "amount_minor": -9000, "narration": "Lunch", "reference": None},
        ]
        self.assertEqual([r["ordinal"] for r in assign_ordinals(rows)], [0, 1, 0])


if __name__ == "__main__":
    unittest.main()
