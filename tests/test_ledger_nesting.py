import unittest

from hearthledger import ledger
from tests.fixtures.household import new_db


class NestedTransaction(unittest.TestCase):
    def test_inner_failure_rolls_back_inner_only(self):
        conn = new_db()
        self.addCleanup(conn.close)
        with ledger.transaction(conn):
            ledger.add_bank(conn, "zz", "Outer Bank")
            with self.assertRaises(RuntimeError):
                with ledger.transaction(conn):
                    ledger.add_bank(conn, "yy", "Inner Bank")
                    raise RuntimeError("boom")
        ids = {r[0] for r in conn.execute("SELECT bank_id FROM banks")}
        self.assertIn("zz", ids)
        self.assertNotIn("yy", ids)


    def test_sqlite_auto_rollback_surfaces_the_real_error(self):
        import sqlite3
        conn = new_db()
        self.addCleanup(conn.close)
        ledger.add_bank(conn, "zz", "Outer Bank")
        with self.assertRaises(sqlite3.IntegrityError):
            with ledger.transaction(conn):
                with ledger.transaction(conn):
                    conn.execute("INSERT OR ROLLBACK INTO banks (bank_id, name) VALUES ('zz', 'dup')")
        self.assertFalse(conn.in_transaction)


if __name__ == "__main__":
    unittest.main()
