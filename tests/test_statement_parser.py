"""The generic, profile-driven statement parser, fed synthetic pages (no PDF needed)."""
import unittest

from hearthledger.banks import Profile, load_profile
from hearthledger.statement_parser import Page, ParseError, parse_pages

HEADER = ["Date", "Transaction Details", "Chq No.", "Withdrawal", "Deposits", "Balance"]
PREAMBLE = ["Scheme Code: TEST Joint Holder: - Nominee: TEST", None, None, None, None, None]
PERIOD = "Statement for Account No. XXXXXXXX0001 for the period from 01-10-2026 to 31-10-2026"


def axis_pages(rows_p1, rows_p2, closing="1,000.00", opening="1,000.00"):
    p1 = Page(text=f"Axis Bank\n{PERIOD}\nOpening Balance {opening}",
              tables=[[["Account No.", "Branch"], ["X", "Y"]],
                      [PREAMBLE, HEADER, [f"Opening Balance {opening}", None, None, None, None, None]] + rows_p1])
    p2 = Page(text=f"Closing Balance {closing}",
              tables=[[PREAMBLE, HEADER] + rows_p2 + [[f"Closing Balance {closing}", None, None, None, None, None]]])
    interest = Page(text="interest details",
                    tables=[[["Currency", "Type", "x", "Interest", "Tax", "Net"], ["INR", "A", "B", "349.00", "0.00", "349.00"]]])
    return [p1, p2, interest]


ROWS_P1 = [
    ["01-10-2026", "UPI/P2M/412345678901/Tea Stall /UPI/AXIS BANK", "", "40.00", "", "960.00"],
    ["01-10-2026", "UPI/P2M/412345678902/Book\nShop /UPI/AXIS BANK", "", "60.00", "", "900.00"],
]
ROWS_P2 = [
    ["02-10-2026", "NEFT/N123456789012345/ACME TEST LTD/SALARY", "", "", "100.00", "1,000.00"],
]


class AxisLayout(unittest.TestCase):
    def setUp(self):
        self.profile = load_profile("axis")

    def test_rows_across_pages_with_repeated_headers(self):
        st = parse_pages(axis_pages(ROWS_P1, ROWS_P2), self.profile)
        self.assertEqual([r["amount_minor"] for r in st.rows], [-4000, -6000, 10000])
        self.assertEqual([r["balance_minor"] for r in st.rows], [96000, 90000, 100000])
        self.assertEqual((st.opening_minor, st.closing_minor), (100000, 100000))
        self.assertEqual((st.period_from, st.period_to), ("2026-10-01", "2026-10-31"))

    def test_multiline_narration_is_joined(self):
        st = parse_pages(axis_pages(ROWS_P1, ROWS_P2), self.profile)
        self.assertEqual(st.rows[1]["narration"], "UPI/P2M/412345678902/Book Shop /UPI/AXIS BANK")

    def test_rails_fields_are_filled(self):
        st = parse_pages(axis_pages(ROWS_P1, ROWS_P2), self.profile)
        self.assertEqual((st.rows[0]["channel"], st.rows[0]["reference"], st.rows[0]["counterparty"]),
                         ("upi", "412345678901", "Tea Stall"))

    def test_tables_after_closing_balance_are_ignored(self):
        st = parse_pages(axis_pages(ROWS_P1, ROWS_P2), self.profile)
        self.assertEqual(len(st.rows), 3)

    def test_wrapped_row_without_date_continues_previous_row(self):
        rows = ROWS_P1 + [["", "continued text", "", "", "", ""]]
        st = parse_pages(axis_pages(rows, ROWS_P2), self.profile)
        self.assertTrue(st.rows[1]["narration"].endswith("continued text"))

    def test_running_balance_mismatch_is_reported_with_row(self):
        bad = [ROWS_P1[0], ["01-10-2026", "UPI/P2M/412345678902/Book Shop", "", "60.00", "", "899.00"]]
        with self.assertRaises(ParseError) as cm:
            parse_pages(axis_pages(bad, ROWS_P2), self.profile)
        self.assertEqual(cm.exception.kind, "unbalanced")
        self.assertIn("row 2", str(cm.exception))

    def test_closing_balance_mismatch_is_unbalanced(self):
        with self.assertRaises(ParseError) as cm:
            parse_pages(axis_pages(ROWS_P1, ROWS_P2, closing="1,001.00"), self.profile)
        self.assertEqual(cm.exception.kind, "unbalanced")

    def test_opening_amount_split_across_cells(self):
        pages = axis_pages(ROWS_P1, ROWS_P2)
        pages[0].tables[1][2] = ["Opening Balance 1", ",000.00", None, None, None, None]
        st = parse_pages(pages, self.profile)
        self.assertEqual(st.opening_minor, 100000)

    def assertKind(self, pages, kind):
        with self.assertRaises(ParseError) as cm:
            parse_pages(pages, self.profile)
        self.assertEqual(cm.exception.kind, kind, str(cm.exception))
        return str(cm.exception)

    def test_missing_closing_row_fails(self):
        pages = axis_pages(ROWS_P1, ROWS_P2)
        pages[1].tables[0].pop()
        self.assertKind(pages, "parse_failed")

    def test_missing_opening_row_fails(self):
        pages = axis_pages(ROWS_P1, ROWS_P2)
        del pages[0].tables[1][2]
        self.assertKind(pages, "parse_failed")

    def test_unrecognised_wider_table_after_header_fails(self):
        pages = axis_pages(ROWS_P1, [])
        pages[1].tables.insert(0, [["02-10-2026", "NEFT/N1/ACME TEST LTD", "", "", "100.00", "1,000.00", "x"]])
        self.assertKind(pages, "parse_failed")

    def test_blank_balance_does_not_skip_the_check(self):
        rows = [["01-10-2026", "UPI/P2M/412345678901/Tea Stall", "", "40.00", "", ""],
                ["01-10-2026", "UPI/P2M/412345678902/Book Shop", "", "60.00", "", "899.00"]]
        self.assertKind(axis_pages(rows, ROWS_P2), "unbalanced")

    def test_error_messages_carry_no_narration_or_amounts(self):
        both = [["01-10-2026", "UPI/P2A/412345678901/Ravi Test", "", "40.00", "5.00", "960.00"]]
        msg = self.assertKind(axis_pages(both, ROWS_P2), "parse_failed")
        bad = [ROWS_P1[0], ["01-10-2026", "UPI/P2M/412345678902/Book Shop", "", "60.00", "", "899.00"]]
        msg += self.assertKind(axis_pages(bad, ROWS_P2), "unbalanced")
        msg += self.assertKind(axis_pages(ROWS_P1, ROWS_P2, closing="1,001.00"), "unbalanced")
        for leaked in ("Ravi", "4123", "40.00", "899", "960", "1,001", "1001"):
            self.assertNotIn(leaked, msg)
        self.assertIn("row 1", msg)

    def test_merged_amount_cell_is_parse_failed_not_a_crash(self):
        rows = [["01-10-2026", "UPI/P2M/412345678901/Tea Stall", "", "1,000.00\n2,000.00", "", "960.00"]]
        msg = self.assertKind(axis_pages(rows, ROWS_P2), "parse_failed")
        self.assertNotIn("1,000.00", msg)

    def test_account_hint_is_last4_of_the_printed_number(self):
        st = parse_pages(axis_pages(ROWS_P1, ROWS_P2), self.profile)
        self.assertEqual(st.account_last4, "0001")

    def test_no_header_means_parse_failed(self):
        with self.assertRaises(ParseError) as cm:
            parse_pages([Page(text="Axis Bank", tables=[[["a", "b"], ["c", "d"]]])], self.profile)
        self.assertEqual(cm.exception.kind, "parse_failed")


class SecondBankNeedsNoCode(unittest.TestCase):
    """A different layout (signed amounts + Dr/Cr column, other header names) from profile data only."""

    def test_signed_amount_with_drcr_column(self):
        profile = Profile.from_dict({
            "bank_id": "testbank", "name": "Test Bank",
            "detect": {"any_text": ["Test Bank"]},
            "period": {"regex": r"From (?P<from>\S+) To (?P<to>\S+)"},
            "table": {
                "columns": {"date": ["txn date"], "narration": ["narration"], "amount": ["amount"],
                            "drcr": ["dr/cr"], "balance": ["closing bal"]},
                "amount_style": "signed",
                "opening_row": "^B/F", "closing_row": "^C/F",
            },
        })
        pages = [Page(text="Test Bank From 01/11/2026 To 30/11/2026", tables=[[
            ["Txn Date", "Narration", "Amount", "Dr/Cr", "Closing Bal"],
            ["B/F 500.00", None, None, None, None],
            ["03 Nov 2026", "POS/TEST STORE", "200.00", "DR", "300.00"],
            ["04 Nov 2026", "IMPS/P2A/612345678901/Asha Test", "50.00", "CR", "350.00"],
            ["C/F 350.00", None, None, None, None],
        ]])]
        st = parse_pages(pages, profile)
        self.assertEqual([r["amount_minor"] for r in st.rows], [-20000, 5000])
        self.assertEqual([r["tx_date"] for r in st.rows], ["2026-11-03", "2026-11-04"])
        self.assertEqual((st.opening_minor, st.closing_minor), (50000, 35000))
        self.assertEqual(st.rows[0]["channel"], "card")


class Profiles(unittest.TestCase):
    def test_axis_detects_its_own_text(self):
        self.assertTrue(load_profile("axis").detects("... AXIS BANK LTD statement ..."))
        self.assertFalse(load_profile("axis").detects("HDFC Bank statement"))

    def test_unknown_bank_raises(self):
        with self.assertRaises(KeyError):
            load_profile("nobank")

    def test_local_profile_dir_adds_a_bank(self):
        import os, tempfile
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "newbank.toml"), "w") as f:
                f.write('bank_id = "newbank"\nname = "New Bank"\n[detect]\nany_text = ["New Bank"]\n'
                        '[table.columns]\ndate = ["date"]\nnarration = ["details"]\ndebit = ["debit"]\n'
                        'credit = ["credit"]\nbalance = ["balance"]\n')
            self.assertEqual(load_profile("newbank", extra_dirs=[d]).name, "New Bank")


if __name__ == "__main__":
    unittest.main()
