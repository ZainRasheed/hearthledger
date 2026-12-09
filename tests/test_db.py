import os
import tempfile
import unittest

from hearthledger import db


class Migrate(unittest.TestCase):
    def test_creates_core_tables(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        db.migrate(conn)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("users", "bank_accounts", "groups", "group_members", "group_accounts",
                  "statements", "transactions", "tags", "transaction_tags", "transfer_links",
                  "assumptions", "questions", "runs", "stage_runs"):
            self.assertIn(t, names)

    def test_is_idempotent_and_records_version(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        first = db.migrate(conn)
        second = db.migrate(conn)
        self.assertGreaterEqual(len(first), 1)
        self.assertEqual(second, [])
        self.assertEqual(db.schema_version(conn), max(first))

    def test_foreign_keys_enforced(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        db.migrate(conn)
        with self.assertRaises(Exception):
            conn.execute("INSERT INTO bank_accounts (account_id, user_id, bank_id, last4) "
                         "VALUES ('acc_x', 'nobody', 'nobank', '1234')")

    def test_seeds_category_and_system_tags(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        db.migrate(conn)
        tags = {r["tag"]: r["kind"] for r in conn.execute("SELECT tag, kind FROM tags")}
        self.assertEqual(tags["groceries"], "category")
        self.assertEqual(tags["transfer:self"], "system")

    def test_file_database_uses_wal(self):
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(os.path.join(d, "l.db"))
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(mode, "wal")
            conn.close()


if __name__ == "__main__":
    unittest.main()
