import unittest

from hearthledger import ledger
from tests.fixtures.household import household, new_db, row


class Accounts(unittest.TestCase):
    def setUp(self):
        self.conn = new_db()
        self.addCleanup(self.conn.close)
        self.h = household(self.conn)

    def test_account_stores_only_last4(self):
        acc = ledger.add_account(self.conn, self.h["asha"], "axis", "1111 2222 3333 9876", actor="test")
        r = self.conn.execute("SELECT last4 FROM bank_accounts WHERE account_id=?", (acc,)).fetchone()
        self.assertEqual(r["last4"], "9876")
        dump = "\n".join(self.conn.iterdump())
        self.assertNotIn("111122223333", dump)

    def test_list_accounts_filters_by_user(self):
        mine = {a["account_id"] for a in ledger.list_accounts(self.conn, self.h["ravi"])}
        self.assertEqual(mine, {self.h["ravi_axis"]})
        self.assertEqual(len(ledger.list_accounts(self.conn)), 3)

    def test_ids_are_random_not_derived(self):
        self.assertTrue(self.h["asha"].startswith("u_"))
        self.assertTrue(self.h["asha_axis"].startswith("acc_"))
        self.assertNotIn("asha", self.h["asha_axis"].lower())


class Groups(unittest.TestCase):
    def setUp(self):
        self.conn = new_db()
        self.addCleanup(self.conn.close)
        self.h = household(self.conn)

    def test_creator_is_owner(self):
        r = self.conn.execute("SELECT role FROM group_members WHERE group_id=? AND user_id=?",
                              (self.h["home"], self.h["asha"])).fetchone()
        self.assertEqual(r["role"], "owner")

    def test_member_shares_own_account(self):
        ledger.share_account(self.conn, self.h["home"], self.h["asha_axis"], self.h["asha"], actor="test")
        self.assertEqual(ledger.group_account_ids(self.conn, self.h["home"]), [self.h["asha_axis"]])

    def test_cannot_share_someone_elses_account(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.share_account(self.conn, self.h["home"], self.h["asha_axis"], self.h["ravi"], actor="test")

    def test_non_member_cannot_share(self):
        outsider = ledger.add_user(self.conn, "Out Sider", actor="test")
        acc = ledger.add_account(self.conn, outsider, "axis", "0009", actor="test")
        with self.assertRaises(ledger.LedgerError):
            ledger.share_account(self.conn, self.h["home"], acc, outsider, actor="test")

    def test_unshare_and_leave_remove_visibility(self):
        g = self.h["home"]
        ledger.share_account(self.conn, g, self.h["asha_axis"], self.h["asha"], actor="test")
        ledger.share_account(self.conn, g, self.h["ravi_axis"], self.h["ravi"], actor="test")
        ledger.unshare_account(self.conn, g, self.h["asha_axis"], self.h["asha"], actor="test")
        self.assertEqual(ledger.group_account_ids(self.conn, g), [self.h["ravi_axis"]])
        ledger.leave_group(self.conn, g, self.h["ravi"], actor="test")
        self.assertEqual(ledger.group_account_ids(self.conn, g), [])


class Ingest(unittest.TestCase):
    def setUp(self):
        self.conn = new_db()
        self.addCleanup(self.conn.close)
        self.h = household(self.conn)
        self.rows = [
            row("01-11-2026", "-40.00", "UPI/Tea Stall", balance="1,000.00"),
            row("01-11-2026", "-40.00", "UPI/Tea Stall", balance="960.00"),
            row("02-11-2026", "50,000.00", "NEFT/SALARY/ACME TEST LTD", balance="50,960.00"),
        ]

    def test_inserts_normalised_rows(self):
        res = ledger.ingest_rows(self.conn, self.h["asha_axis"], self.rows, actor="test")
        self.assertEqual(res, {"inserted": 3, "skipped": 0})
        r = self.conn.execute("SELECT tx_date, amount_minor, balance_minor FROM transactions "
                              "ORDER BY tx_id DESC LIMIT 1").fetchone()
        self.assertEqual(tuple(r), ("2026-11-02", 5000000, 5096000))

    def test_reingest_skips_everything(self):
        ledger.ingest_rows(self.conn, self.h["asha_axis"], self.rows, actor="test")
        res = ledger.ingest_rows(self.conn, self.h["asha_axis"], self.rows, actor="test")
        self.assertEqual(res, {"inserted": 0, "skipped": 3})

    def test_overlapping_statement_only_adds_new_rows(self):
        ledger.ingest_rows(self.conn, self.h["asha_axis"], self.rows[:2], actor="test")
        res = ledger.ingest_rows(self.conn, self.h["asha_axis"], self.rows[1:], actor="test")
        self.assertEqual(res, {"inserted": 1, "skipped": 1})

    def test_rows_without_balance_use_ordinals(self):
        rows = [row("01-11-2026", "-40", "Tea"), row("01-11-2026", "-40", "Tea")]
        res = ledger.ingest_rows(self.conn, self.h["asha_axis"], rows, actor="test")
        self.assertEqual(res["inserted"], 2)

    def test_bad_row_rolls_back_whole_batch(self):
        bad = self.rows + [row("31-02-2026", "-1", "Bad date")]
        with self.assertRaises(ValueError):
            ledger.ingest_rows(self.conn, self.h["asha_axis"], bad, actor="test")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM transactions").fetchone()[0], 0)


class Apply(unittest.TestCase):
    def setUp(self):
        self.conn = new_db()
        self.addCleanup(self.conn.close)
        self.h = household(self.conn)
        ledger.ingest_rows(self.conn, self.h["asha_axis"], [
            row("01-11-2026", "-40.00", "UPI/Tea Stall", balance="1000"),
            row("02-11-2026", "-1,200.00", "UPI/Shop A", balance="-200"),
        ], actor="test")
        self.ids = [r[0] for r in self.conn.execute("SELECT tx_id FROM transactions ORDER BY tx_id")]

    def test_pending_lists_new_rows(self):
        self.assertEqual([r["tx_id"] for r in ledger.pending(self.conn, limit=10)], self.ids)

    def test_model_tag_with_assumption_marks_assumed(self):
        ledger.apply_batch(self.conn, [{
            "tx_id": self.ids[0], "tags": ["dining"], "summary": "Tea - Tea Stall",
            "source": "model", "confidence": 0.8, "reason": "tea stall name"}], actor="bank-summarizer")
        tx = self.conn.execute("SELECT state, summary, updated_by FROM transactions WHERE tx_id=?",
                               (self.ids[0],)).fetchone()
        self.assertEqual(tuple(tx), ("assumed", "Tea - Tea Stall", "bank-summarizer"))
        a = self.conn.execute("SELECT field, value, confidence FROM assumptions").fetchall()
        self.assertIn(("tag", "dining", 0.8), [tuple(x) for x in a])
        self.assertEqual([r["tx_id"] for r in ledger.pending(self.conn, limit=10)], [self.ids[1]])

    def test_user_answer_marks_confirmed(self):
        ledger.apply_batch(self.conn, [{"tx_id": self.ids[1], "tags": ["shopping"],
                                        "summary": "Shop A", "source": "user"}], actor="user:x")
        state = self.conn.execute("SELECT state FROM transactions WHERE tx_id=?", (self.ids[1],)).fetchone()[0]
        self.assertEqual(state, "confirmed")

    def test_model_cannot_overwrite_user_confirmed_row(self):
        ledger.apply_batch(self.conn, [{"tx_id": self.ids[1], "tags": ["rent"], "summary": "Rent",
                                        "source": "user"}], actor="user:x")
        with self.assertRaises(ledger.LedgerError):
            ledger.apply_batch(self.conn, [{"tx_id": self.ids[1], "tags": ["dining"], "summary": "x",
                                            "source": "model", "confidence": 0.3}], actor="bank-summarizer")
        tx = self.conn.execute("SELECT state FROM transactions WHERE tx_id=?", (self.ids[1],)).fetchone()
        tags = {r[0] for r in self.conn.execute("SELECT tag FROM transaction_tags WHERE tx_id=?", (self.ids[1],))}
        self.assertEqual((tx[0], tags), ("confirmed", {"rent"}))

    def test_unknown_tag_rejects_whole_batch(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.apply_batch(self.conn, [
                {"tx_id": self.ids[0], "tags": ["dining"], "summary": "Tea", "source": "model", "confidence": 0.9},
                {"tx_id": self.ids[1], "tags": ["made-up"], "summary": "x", "source": "model", "confidence": 0.9},
            ], actor="test")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM transaction_tags").fetchone()[0], 0)

    def test_agents_cannot_set_system_tags(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.apply_batch(self.conn, [{"tx_id": self.ids[0], "tags": ["transfer:self"],
                                            "summary": "x", "source": "model", "confidence": 0.9}], actor="test")

    def test_summary_longer_than_eight_words_rejected(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.apply_batch(self.conn, [{"tx_id": self.ids[0], "tags": ["dining"], "source": "model",
                                            "confidence": 0.9,
                                            "summary": "one two three four five six seven eight nine"}],
                               actor="test")


if __name__ == "__main__":
    unittest.main()
