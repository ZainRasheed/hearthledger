import unittest

from hearthledger import ledger, linker
from tests.fixtures.household import household, new_db, row

TODAY = "2026-11-30"


class LinkerCase(unittest.TestCase):
    def setUp(self):
        self.conn = new_db()
        self.addCleanup(self.conn.close)
        self.h = household(self.conn)

    def ingest(self, account, *rows):
        ledger.ingest_rows(self.conn, self.h[account], list(rows), actor="test")
        return [r[0] for r in self.conn.execute(
            "SELECT tx_id FROM transactions WHERE account_id=? ORDER BY tx_id", (self.h[account],))]

    def links(self):
        return [dict(r) for r in self.conn.execute(
            "SELECT kind, out_tx_id, in_tx_id, status, confidence FROM transfer_links ORDER BY link_id")]

    def tags(self, tx_id):
        return {r[0] for r in self.conn.execute("SELECT tag FROM transaction_tags WHERE tx_id=?", (tx_id,))}


class SelfTransfer(LinkerCase):
    def test_same_reference_same_day_is_confirmed_self_transfer(self):
        out = self.ingest("asha_axis", row("03-11-2026", "-500.00", "IMPS/412345678901/To own a/c XX0002",
                                           balance="1000", reference="412345678901", channel="imps"))
        inn = self.ingest("asha_hdfc", row("03-11-2026", "500.00", "IMPS-412345678901-From XX0001",
                                           balance="900", reference="412345678901", channel="imps"))
        linker.link(self.conn, today=TODAY)
        [l] = self.links()
        self.assertEqual((l["kind"], l["out_tx_id"], l["in_tx_id"], l["status"]),
                         ("self_transfer", out[0], inn[0], "confirmed"))
        self.assertIn("transfer:self", self.tags(out[0]))
        self.assertIn("transfer:self", self.tags(inn[0]))

    def test_running_twice_does_not_duplicate(self):
        self.ingest("asha_axis", row("03-11-2026", "-500", "x", balance="1", reference="R1", channel="imps"))
        self.ingest("asha_hdfc", row("03-11-2026", "500", "y", balance="1", reference="R1", channel="imps"))
        linker.link(self.conn, today=TODAY)
        linker.link(self.conn, today=TODAY)
        self.assertEqual(len(self.links()), 1)


class Rejections(LinkerCase):
    def test_rejected_pair_is_not_linked_again(self):
        self.ingest("asha_axis", row("03-11-2026", "-500", "x", balance="1", reference="R1", channel="imps"))
        self.ingest("asha_hdfc", row("03-11-2026", "500", "y", balance="1", reference="R1", channel="imps"))
        linker.link(self.conn, today=TODAY)
        [l] = self.conn.execute("SELECT link_id FROM transfer_links").fetchall()
        linker.set_link_status(self.conn, l[0], "rejected", actor="user:asha")
        linker.link(self.conn, today=TODAY)
        statuses = [r[0] for r in self.conn.execute("SELECT status FROM transfer_links")]
        self.assertEqual(statuses, ["rejected"])

    def test_rejecting_removes_system_tags(self):
        out = self.ingest("asha_axis", row("03-11-2026", "-500", "x", balance="1", reference="R1", channel="imps"))
        self.ingest("asha_hdfc", row("03-11-2026", "500", "y", balance="1", reference="R1", channel="imps"))
        linker.link(self.conn, today=TODAY)
        [l] = self.conn.execute("SELECT link_id FROM transfer_links").fetchall()
        linker.set_link_status(self.conn, l[0], "rejected", actor="user:asha")
        self.assertNotIn("transfer:self", self.tags(out[0]))


class UserToUser(LinkerCase):
    def test_transfer_between_users_is_user_to_user(self):
        out = self.ingest("ravi_axis", row("10-11-2026", "-1,200.00", "UPI/512345678901/Asha",
                                           balance="5000", reference="512345678901", channel="upi"))
        inn = self.ingest("asha_axis", row("11-11-2026", "1,200.00", "UPI/512345678901/Ravi",
                                           balance="2200", reference="512345678901", channel="upi"))
        linker.link(self.conn, today=TODAY)
        [l] = self.links()
        self.assertEqual((l["kind"], l["out_tx_id"], l["in_tx_id"], l["status"]),
                         ("user_to_user", out[0], inn[0], "confirmed"))
        self.assertIn("transfer:user", self.tags(inn[0]))


class Scoring(LinkerCase):
    def test_weak_match_is_dropped(self):
        self.ingest("asha_axis", row("03-11-2026", "-250", "Shop", balance="1"))
        self.ingest("ravi_axis", row("03-11-2026", "250", "Refund", balance="1"))
        linker.link(self.conn, today=TODAY)
        self.assertEqual(self.links(), [])

    def test_medium_match_is_proposed_not_confirmed(self):
        self.ingest("asha_axis", row("03-11-2026", "-700", "To XX0002", balance="1"))
        self.ingest("asha_hdfc", row("03-11-2026", "700", "Deposit", balance="1"))
        linker.link(self.conn, today=TODAY)
        [l] = self.links()
        self.assertEqual(l["status"], "proposed")
        self.assertAlmostEqual(l["confidence"], 0.5)

    def test_more_than_two_days_apart_is_not_a_candidate(self):
        self.ingest("asha_axis", row("01-11-2026", "-500", "x", balance="1", reference="R9"))
        self.ingest("asha_hdfc", row("05-11-2026", "500", "y", balance="1", reference="R9"))
        linker.link(self.conn, today=TODAY)
        self.assertEqual(self.links(), [])

    def test_ambiguous_credit_goes_to_matching_reference(self):
        out = self.ingest("asha_axis", row("03-11-2026", "-300", "x", balance="1", reference="R7", channel="upi"))
        self.ingest("asha_hdfc", row("03-11-2026", "300", "other", balance="5", channel="upi"))
        inn = self.ingest("ravi_axis", row("03-11-2026", "300", "y", balance="1", reference="R7", channel="upi"))
        linker.link(self.conn, today=TODAY)
        confirmed = [l for l in self.links() if l["status"] == "confirmed"]
        self.assertEqual([(l["out_tx_id"], l["in_tx_id"]) for l in confirmed], [(out[0], inn[0])])

    def test_rows_outside_window_are_ignored(self):
        self.ingest("asha_axis", row("01-01-2026", "-500", "x", balance="1", reference="R2"))
        self.ingest("asha_hdfc", row("01-01-2026", "500", "y", balance="1", reference="R2"))
        linker.link(self.conn, today=TODAY, window_days=60)
        self.assertEqual(self.links(), [])


class OnBehalfAndStats(LinkerCase):
    """Asha pays Shop A 1,200; Ravi then pays Asha back. Ravi really paid the shop."""

    def setUp(self):
        super().setUp()
        self.paid = self.ingest("asha_axis",
                                row("10-11-2026", "-1,200.00", "UPI/Shop A", balance="8800"))[0]
        ledger.apply_batch(self.conn, [{"tx_id": self.paid, "tags": ["dining"], "summary": "Dinner - Shop A",
                                        "source": "user"}], actor="user:asha")
        self.ingest("ravi_axis", row("12-11-2026", "-1,200.00", "UPI/612345678901/Asha", balance="3800",
                                     reference="612345678901", channel="upi"))
        self.ingest("asha_axis", row("12-11-2026", "1,200.00", "UPI/612345678901/Ravi", balance="10000",
                                     reference="612345678901", channel="upi"))
        linker.link(self.conn, today=TODAY)
        self.transfer = self.conn.execute(
            "SELECT link_id FROM transfer_links WHERE kind='user_to_user'").fetchone()[0]

    def test_full_repayment_moves_spend_to_repayer(self):
        linker.add_on_behalf(self.conn, self.paid, self.transfer, share_minor=120000, actor="user:asha")
        s = linker.spend(self.conn)
        self.assertEqual(s["by_user"].get(self.h["asha"], 0), 0)
        self.assertEqual(s["by_user"][self.h["ravi"]], 120000)
        self.assertEqual(s["by_tag"]["dining"], 120000)
        self.assertEqual(s["income_by_user"], {})          # the repayment is not income
        self.assertIn("on-behalf", self.tags(self.paid))

    def test_partial_repayment_splits_spend(self):
        linker.add_on_behalf(self.conn, self.paid, self.transfer, share_minor=50000, actor="user:asha")
        s = linker.spend(self.conn)
        self.assertEqual(s["by_user"][self.h["asha"]], 70000)
        self.assertEqual(s["by_user"][self.h["ravi"]], 50000)

    def test_share_cannot_exceed_payment_or_transfer(self):
        with self.assertRaises(ledger.LedgerError):
            linker.add_on_behalf(self.conn, self.paid, self.transfer, share_minor=130000, actor="user:asha")

    def test_payment_must_belong_to_the_user_who_was_repaid(self):
        other = self.ingest("ravi_axis", row("09-11-2026", "-1,200.00", "UPI/Shop B", balance="5000"))[0]
        with self.assertRaises(ledger.LedgerError):
            linker.add_on_behalf(self.conn, other, self.transfer, share_minor=120000, actor="user:asha")

    def test_without_link_transfer_is_still_not_spend(self):
        s = linker.spend(self.conn)
        self.assertEqual(s["by_user"][self.h["asha"]], 120000)
        self.assertNotIn(self.h["ravi"], s["by_user"])

    def _second_payment(self):
        pid = self.ingest("asha_axis", row("11-11-2026", "-1,200.00", "UPI/Shop B", balance="7600"))[-1]
        return pid

    def test_one_transfer_cannot_repay_two_payments_in_full(self):
        linker.add_on_behalf(self.conn, self.paid, self.transfer, share_minor=120000, actor="user:asha")
        with self.assertRaises(ledger.LedgerError):
            linker.add_on_behalf(self.conn, self._second_payment(), self.transfer, share_minor=120000,
                                 actor="user:asha")

    def test_user_scope_includes_shares_borne_for_others(self):
        linker.add_on_behalf(self.conn, self.paid, self.transfer, share_minor=50000, actor="user:asha")
        ravi = linker.spend(self.conn, user_id=self.h["ravi"])
        asha = linker.spend(self.conn, user_id=self.h["asha"])
        self.assertEqual(ravi["by_user"], {self.h["ravi"]: 50000})
        self.assertEqual(ravi["by_tag"], {"dining": 50000})
        self.assertEqual(asha["by_user"], {self.h["asha"]: 70000})
        self.assertEqual(asha["by_tag"], {"dining": 70000})

    def test_shares_ignored_once_transfer_is_rejected(self):
        linker.add_on_behalf(self.conn, self.paid, self.transfer, share_minor=120000, actor="user:asha")
        linker.set_link_status(self.conn, self.transfer, "rejected", actor="user:asha")
        s = linker.spend(self.conn)
        self.assertEqual(s["by_user"][self.h["asha"]], 120000)
        self.assertEqual(s["by_user"][self.h["ravi"]], 120000)   # the transfer debit only, no share on top

    def test_merchant_payment_tagged_on_behalf_still_needs_a_category(self):
        untagged = self._second_payment()
        lid = self.transfer
        linker.add_on_behalf(self.conn, untagged, lid, share_minor=120000, actor="user:asha")
        self.assertIn(untagged, [r["tx_id"] for r in ledger.pending(self.conn, limit=50)])

    def test_group_scope_only_counts_shared_accounts(self):
        ledger.share_account(self.conn, self.h["home"], self.h["ravi_axis"], self.h["ravi"], actor="test")
        s = linker.spend(self.conn, group_id=self.h["home"])
        self.assertEqual(s["by_user"], {})                  # Asha's account isn't shared; Ravi's row is a transfer


if __name__ == "__main__":
    unittest.main()
