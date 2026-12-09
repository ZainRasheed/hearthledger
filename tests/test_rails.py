import unittest

from hearthledger.rails import parse_narration


class Rails(unittest.TestCase):
    def test_upi_merchant(self):
        r = parse_narration("UPI/P2M/412345678901/Tea Stall /UPI/AXIS BANK")
        self.assertEqual((r["channel"], r["reference"], r["counterparty"], r["counterparty_kind"]),
                         ("upi", "412345678901", "Tea Stall", "merchant"))

    def test_upi_person(self):
        r = parse_narration("UPI/P2A/512345678901/Ravi Test /from A/HDFC BANK LTD")
        self.assertEqual((r["channel"], r["counterparty"], r["counterparty_kind"]), ("upi", "Ravi Test", "person"))

    def test_neft(self):
        r = parse_narration("NEFT/N123456789012345/ACME TEST LTD/SALARY")
        self.assertEqual((r["channel"], r["reference"], r["counterparty"]), ("neft", "N123456789012345", "ACME TEST LTD"))

    def test_imps(self):
        r = parse_narration("MMT/IMPS/612345678901/Asha Test/HDFC")
        self.assertEqual((r["channel"], r["reference"], r["counterparty"]), ("imps", "612345678901", "Asha Test"))

    def test_ach_debit(self):
        r = parse_narration("ACH-DR-TEST INSURANCE CO-0001-2026")
        self.assertEqual((r["channel"], r["counterparty"]), ("ach", "TEST INSURANCE CO"))

    def test_interest(self):
        self.assertEqual(parse_narration("SB:000000000000001:Int.Pd:01-07-2026 to 30-09-2026")["channel"], "interest")

    def test_atm_and_card_and_charges(self):
        self.assertEqual(parse_narration("ATM-CASH/TEST ATM/BLR")["channel"], "atm")
        self.assertEqual(parse_narration("POS/TEST STORE/BLR")["channel"], "card")
        self.assertEqual(parse_narration("SMS ALERT CHRGS QTR")["channel"], "charge")

    def test_older_axis_upi_transfer_to_and_from(self):
        r = parse_narration("UPI TRANSFER TO RAVI TEST (612345678901)")
        self.assertEqual((r["channel"], r["reference"], r["counterparty"], r["counterparty_kind"]),
                         ("upi", "612345678901", "RAVI TEST", "person"))
        r = parse_narration("UPI TRANSFER FROM ASHA TEST (612345678902)")
        self.assertEqual((r["channel"], r["counterparty"]), ("upi", "ASHA TEST"))

    def test_older_axis_upi_to_with_colon(self):
        r = parse_narration("UPI TO TESTSHOP : TEST SHOP PVT (612345678903)")
        self.assertEqual((r["channel"], r["reference"], r["counterparty"]), ("upi", "612345678903", "TEST SHOP PVT"))

    def test_older_axis_neft_transfer_from(self):
        r = parse_narration("NEFT TRANSFER FROM ACME TEST LTD TESTN12345678 X(TEST BANK OF X)")
        self.assertEqual((r["channel"], r["counterparty"]), ("neft", "ACME TEST LTD"))

    def test_unknown_is_other_with_no_counterparty(self):
        r = parse_narration("SOMETHING ODD 123")
        self.assertEqual((r["channel"], r["reference"], r["counterparty"]), ("other", None, None))

    def test_extra_whitespace_and_case(self):
        r = parse_narration("  upi/p2m/412345678901/  Tea   Stall /UPI ")
        self.assertEqual((r["channel"], r["counterparty"]), ("upi", "Tea Stall"))


if __name__ == "__main__":
    unittest.main()
