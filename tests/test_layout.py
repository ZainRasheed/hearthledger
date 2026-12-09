import unittest

from hearthledger.layout import mask_text, masked_layout
from hearthledger.statement_parser import Page


class Mask(unittest.TestCase):
    def test_header_words_stay_readable(self):
        self.assertEqual(mask_text("Date Transaction Details Chq No. Withdrawal Deposits Balance"),
                         "Date Transaction Details Chq No. Withdrawal Deposits Balance")

    def test_names_and_numbers_are_masked(self):
        out = mask_text("UPI/P2A/612345678901/Asha Test/HDFC Ref 9876543210 1,234.50")
        for secret in ("Asha", "Test", "6123", "9876", "1,234.50"):
            self.assertNotIn(secret, out)
        self.assertIn("UPI/P2A/999999999999/", out)
        self.assertIn("9,999.99", out)

    def test_email_and_upi_handle_are_masked(self):
        out = mask_text("asha.test@oktestbank mail asha@example.com")
        self.assertNotIn("asha", out.lower())
        self.assertNotIn("oktestbank", out.lower())

    def test_tab_glyphs_become_spaces(self):
        self.assertEqual(mask_text("Opening(cid:9)Balance"), "Opening Balance")


class Layout(unittest.TestCase):
    def test_tables_are_summarised_with_masked_samples(self):
        pages = [Page(text="Asha Test\nStatement period", tables=[[
            ["Date", "Particulars", "Debit", "Credit", "Balance"],
            ["01-10-2026", "UPI/Ravi Test", "40.00", "", "960.00"],
        ]])]
        out = masked_layout(pages, sample_rows=2)
        t = out["pages"][0]["tables"][0]
        self.assertEqual((t["rows"], t["width"]), (2, 5))
        self.assertEqual(t["sample"][0], ["Date", "Particulars", "Debit", "Credit", "Balance"])
        self.assertNotIn("Ravi", str(out))
        self.assertNotIn("Asha", str(out))
        self.assertEqual(out["pages"][0]["text_head"][1], "Statement period")


if __name__ == "__main__":
    unittest.main()
