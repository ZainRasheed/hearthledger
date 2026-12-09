import json
import os
import stat
import tempfile
import unittest

from hearthledger import config, statements
from hearthledger.statement_parser import Page
from tests.fixtures.household import household, new_db
from tests.test_statement_parser import ROWS_P1, ROWS_P2, axis_pages


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = config.Config(home=tmp.name, data=config.load(tmp.name).data)
        os.makedirs(self.cfg.statements_dir)
        self.conn = new_db()
        self.addCleanup(self.conn.close)
        self.h = household(self.conn)
        self.src = os.path.join(tmp.name, "incoming.pdf")
        with open(self.src, "wb") as f:
            f.write(b"%PDF-1.4 fake statement bytes")

    def add(self, path=None):
        return statements.add_statement(self.conn, self.cfg, self.h["asha_axis"], path or self.src, actor="test")


class AddStatement(StoreCase):
    def test_copies_file_privately_and_records_it(self):
        res = self.add()
        row = self.conn.execute("SELECT * FROM statements WHERE statement_id=?", (res["statement_id"],)).fetchone()
        self.assertEqual(row["status"], "received")
        self.assertTrue(row["file_path"].startswith(self.cfg.statements_dir))
        self.assertEqual(stat.S_IMODE(os.stat(row["file_path"]).st_mode), 0o600)
        self.assertFalse(res["duplicate"])

    def test_same_file_twice_is_a_duplicate(self):
        first = self.add()
        second = self.add()
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["statement_id"], second["statement_id"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM statements").fetchone()[0], 1)


class StoreSafety(StoreCase):
    def test_same_file_for_another_account_is_an_error(self):
        self.add()
        with self.assertRaises(statements.ledger.LedgerError):
            statements.add_statement(self.conn, self.cfg, self.h["ravi_axis"], self.src, actor="test")

    def test_failed_insert_leaves_no_file_behind(self):
        with self.assertRaises(Exception):
            statements.add_statement(self.conn, self.cfg, self.h["asha_axis"], self.src, actor="test",
                                     source_id="no_such_source")
        leftovers = [f for _, _, fs in os.walk(self.cfg.statements_dir) for f in fs]
        self.assertEqual(leftovers, [])

    def test_recorded_hash_is_of_the_stored_bytes(self):
        import hashlib
        res = self.add()
        row = self.conn.execute("SELECT file_path, file_sha256 FROM statements").fetchone()
        with open(row["file_path"], "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), row["file_sha256"])


class ParseStatement(StoreCase):
    def parse(self, pages, sid=None, **kw):
        sid = sid or self.add()["statement_id"]
        return statements.parse_statement(self.conn, self.cfg, sid, actor="test",
                                          extractor=lambda path, password=None: pages, **kw)

    def test_good_statement_is_parsed_and_ingested(self):
        res = self.parse(axis_pages(ROWS_P1, ROWS_P2))
        self.assertEqual((res["status"], res["inserted"]), ("parsed", 3))
        st = self.conn.execute("SELECT * FROM statements").fetchone()
        self.assertEqual((st["status"], st["period_from"], st["opening_minor"], st["closing_minor"]),
                         ("parsed", "2026-10-01", 100000, 100000))
        tx = self.conn.execute("SELECT statement_id, channel, counterparty_id FROM transactions ORDER BY tx_id").fetchone()
        self.assertEqual(tx["statement_id"], st["statement_id"])
        self.assertEqual(tx["channel"], "upi")
        cp = self.conn.execute("SELECT kind, name FROM counterparties WHERE counterparty_id=?",
                               (tx["counterparty_id"],)).fetchone()
        self.assertEqual(tuple(cp), ("merchant", "Tea Stall"))

    def test_counterparties_are_reused(self):
        rows = ROWS_P1 + [["01-10-2026", "UPI/P2M/412345678909/tea stall /UPI/AXIS BANK", "", "10.00", "", "890.00"]]
        p2 = [["02-10-2026", "NEFT/N123456789012345/ACME TEST LTD/SALARY", "", "", "110.00", "1,000.00"]]
        self.parse(axis_pages(rows, p2))
        n = self.conn.execute("SELECT count(*) FROM counterparties WHERE lower(name)='tea stall'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_unbalanced_statement_is_marked_and_nothing_ingested(self):
        res = self.parse(axis_pages(ROWS_P1, ROWS_P2, closing="1,001.00"))
        self.assertEqual(res["status"], "unbalanced")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM transactions").fetchone()[0], 0)
        st = self.conn.execute("SELECT status, status_detail FROM statements").fetchone()
        self.assertEqual(st["status"], "unbalanced")
        self.assertIn("closing", st["status_detail"])

    def test_wrong_bank_is_parse_failed(self):
        res = self.parse([Page(text="HDFC Bank statement", tables=[])])
        self.assertEqual(res["status"], "parse_failed")
        self.assertIn("Axis", res["detail"])

    def test_encrypted_pdf_uses_password_ref(self):
        seen = []

        def extractor(path, password=None):
            seen.append(password)
            if password != "pw":
                raise statements.PasswordNeeded("encrypted")
            return axis_pages(ROWS_P1, ROWS_P2)

        sid = self.add()["statement_id"]
        res = statements.parse_statement(self.conn, self.cfg, sid, actor="test", extractor=extractor,
                                         secret_resolver=lambda ref: "pw" if ref == "keychain:hearthledger-axis-pdf" else None)
        self.assertEqual(res["status"], "parsed")
        self.assertEqual(seen, [None, "pw"])

    def test_missing_password_says_which_keychain_entry(self):
        def extractor(path, password=None):
            raise statements.PasswordNeeded("encrypted")

        def resolver(ref):
            raise config.SecretNotFound(ref.split(":", 1)[1])

        sid = self.add()["statement_id"]
        res = statements.parse_statement(self.conn, self.cfg, sid, actor="test", extractor=extractor,
                                         secret_resolver=resolver)
        self.assertEqual(res["status"], "parse_failed")
        self.assertIn("hearthledger-axis-pdf", res["detail"])

    def test_config_overrides_password_ref(self):
        self.cfg.data["banks"] = {"axis": {"pdf_password_ref": "keychain:my-axis"}}
        refs = []

        def extractor(path, password=None):
            if password is None:
                raise statements.PasswordNeeded("encrypted")
            return axis_pages(ROWS_P1, ROWS_P2)

        sid = self.add()["statement_id"]
        statements.parse_statement(self.conn, self.cfg, sid, actor="test", extractor=extractor,
                                   secret_resolver=lambda ref: refs.append(ref) or "x")
        self.assertEqual(refs, ["keychain:my-axis"])

    def test_unexpected_error_marks_parse_failed_and_the_batch_continues(self):
        first = self.add()["statement_id"]
        other = os.path.join(self.cfg.home, "second.pdf")
        with open(other, "wb") as f:
            f.write(b"%PDF-1.4 another")
        statements.add_statement(self.conn, self.cfg, self.h["asha_axis"], other, actor="test")

        def extractor(path, password=None):
            if path.endswith(self.conn.execute("SELECT file_path FROM statements WHERE statement_id=?",
                                               (first,)).fetchone()[0][-10:]):
                raise RuntimeError("Tea Stall 40.00")
            return axis_pages(ROWS_P1, ROWS_P2)

        results = {r["statement_id"]: r for r in
                   statements.parse_pending(self.conn, self.cfg, actor="test", extractor=extractor)}
        self.assertEqual(results[first]["status"], "parse_failed")
        self.assertIn("RuntimeError", results[first]["detail"])
        self.assertNotIn("Tea", results[first]["detail"])
        self.assertEqual(sorted(r["status"] for r in results.values()), ["parse_failed", "parsed"])

    def test_parsed_statement_is_not_parsed_again(self):
        sid = self.add()["statement_id"]
        self.parse(axis_pages(ROWS_P1, ROWS_P2), sid=sid)
        with self.assertRaises(statements.ledger.LedgerError):
            self.parse(axis_pages(ROWS_P1, ROWS_P2), sid=sid)

    def test_statement_for_another_account_number_is_rejected(self):
        pages = axis_pages(ROWS_P1, ROWS_P2)
        pages[0].text = pages[0].text.replace("XXXXXXXX0001", "XXXXXXXX0009")
        res = self.parse(pages)
        self.assertEqual(res["status"], "parse_failed")
        self.assertIn("account", res["detail"])
        self.assertNotIn("0009", res["detail"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM transactions").fetchone()[0], 0)

    def test_parse_pending_skips_failed_unless_retry(self):
        bad = self.add()["statement_id"]
        statements.parse_statement(self.conn, self.cfg, bad, actor="test",
                                   extractor=lambda p, password=None: [Page(text="HDFC", tables=[])])
        results = statements.parse_pending(self.conn, self.cfg, actor="test",
                                           extractor=lambda p, password=None: axis_pages(ROWS_P1, ROWS_P2))
        self.assertEqual(results, [])
        results = statements.parse_pending(self.conn, self.cfg, actor="test", retry=True,
                                           extractor=lambda p, password=None: axis_pages(ROWS_P1, ROWS_P2))
        self.assertEqual([r["status"] for r in results], ["parsed"])


class Layout(StoreCase):
    def test_layout_is_masked_and_uses_the_password(self):
        def extractor(path, password=None):
            if password is None:
                raise statements.PasswordNeeded("encrypted")
            return axis_pages(ROWS_P1, ROWS_P2)

        sid = self.add()["statement_id"]
        out = statements.statement_layout(self.conn, self.cfg, sid, extractor=extractor,
                                          secret_resolver=lambda ref: "pw")
        self.assertEqual(out["pages"][0]["tables"][1]["sample"][1][0], "Date")
        self.assertNotIn("Tea Stall", json.dumps(out))
        self.assertNotIn("412345678901", json.dumps(out))

    def test_layout_reports_missing_password_without_crashing(self):
        def extractor(path, password=None):
            raise statements.PasswordNeeded("encrypted")

        def resolver(ref):
            raise config.SecretNotFound("hearthledger-axis-pdf")

        sid = self.add()["statement_id"]
        out = statements.statement_layout(self.conn, self.cfg, sid, extractor=extractor, secret_resolver=resolver)
        self.assertIn("hearthledger-axis-pdf", out["error"])


@unittest.skipUnless(__import__("importlib").util.find_spec("pdfplumber"), "pdf extra not installed")
class RealPdfEndToEnd(StoreCase):
    def test_generated_pdf_parses(self):
        from tests.fixtures.pdfgen import write_pdf
        from hearthledger.pdf import extract_pages
        path = os.path.join(self.cfg.home, "synthetic.pdf")
        header = ["Date", "Transaction Details", "Chq No.", "Withdrawal", "Deposits", "Balance"]
        write_pdf(path, [
            (["Axis Bank", "Statement for Account No. XXXXXXXX0001 for the period from 01-10-2026 to 31-10-2026"],
             [header, ["Opening Balance 1,000.00", "", "", "", "", ""],
              ["01-10-2026", "UPI/P2M/412345678901/Tea Stall", "", "40.00", "", "960.00"],
              ["02-10-2026", "NEFT/N123456789012345/ACME TEST LTD", "", "", "40.00", "1,000.00"],
              ["Closing Balance 1,000.00", "", "", "", "", ""]]),
        ], col_widths=[60, 210, 45, 70, 70, 70])
        sid = self.add(path)["statement_id"]
        res = statements.parse_statement(self.conn, self.cfg, sid, actor="test", extractor=extract_pages)
        self.assertEqual((res["status"], res["inserted"]), ("parsed", 2), res)


if __name__ == "__main__":
    unittest.main()
