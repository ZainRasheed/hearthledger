import unittest

from hearthledger.money import format_inr, parse_amount


class ParseAmount(unittest.TestCase):
    def test_plain_decimal_becomes_paise(self):
        self.assertEqual(parse_amount("1234.56"), 123456)

    def test_indian_grouping_commas(self):
        self.assertEqual(parse_amount("1,23,456.78"), 12345678)

    def test_rupee_sign_and_spaces(self):
        self.assertEqual(parse_amount(" ₹ 40 "), 4000)

    def test_single_decimal_digit(self):
        self.assertEqual(parse_amount("12.5"), 1250)

    def test_parentheses_mean_negative(self):
        self.assertEqual(parse_amount("(1,000.00)"), -100000)

    def test_dr_suffix_is_negative_cr_is_positive(self):
        self.assertEqual(parse_amount("500.00 Dr"), -50000)
        self.assertEqual(parse_amount("500.00 CR"), 50000)

    def test_two_sign_markers_are_rejected(self):
        for bad in ("-500 Dr", "(500) Dr", "-(500)", "-500 Cr"):
            with self.assertRaises(ValueError, msg=bad):
                parse_amount(bad)

    def test_infinity_and_nan_are_rejected(self):
        for bad in ("Infinity", "NaN", "-inf"):
            with self.assertRaises(ValueError, msg=bad):
                parse_amount(bad)

    def test_blank_and_dash_are_none(self):
        for s in ("", "  ", "-", None):
            self.assertIsNone(parse_amount(s))

    def test_rounds_half_up_beyond_paise(self):
        self.assertEqual(parse_amount("0.005"), 1)

    def test_garbage_raises(self):
        with self.assertRaises(ValueError):
            parse_amount("12abc")


class FormatInr(unittest.TestCase):
    def test_indian_grouping(self):
        self.assertEqual(format_inr(12345678), "₹1,23,456.78")

    def test_negative(self):
        self.assertEqual(format_inr(-1820000), "−₹18,200.00")

    def test_small(self):
        self.assertEqual(format_inr(5), "₹0.05")


if __name__ == "__main__":
    unittest.main()
