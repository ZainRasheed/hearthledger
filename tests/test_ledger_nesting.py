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


if __name__ == "__main__":
    unittest.main()
