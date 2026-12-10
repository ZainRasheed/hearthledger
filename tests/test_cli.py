import contextlib
import io
import json
import os
import pathlib
import stat
import tempfile
import unittest
from unittest import mock

from hearthledger import cli


class CliCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(tmp.name, "hl")
        patcher = mock.patch.dict(os.environ, {"HEARTHLEDGER_HOME": self.home, "HEARTHLEDGER_ACTOR": "test"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tmp.name

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["--json", *args])
        return code, (json.loads(out.getvalue()) if out.getvalue().strip() else None)

    def ok(self, *args):
        code, data = self.run_cli(*args)
        self.assertEqual(code, 0, data)
        return data


class Init(CliCase):
    def test_init_creates_private_home_and_salt(self):
        self.ok("init")
        self.assertEqual(stat.S_IMODE(os.stat(self.home).st_mode), 0o700)
        salt = os.path.join(self.home, "salt")
        self.assertEqual(stat.S_IMODE(os.stat(salt).st_mode), 0o600)
        self.assertTrue(os.path.exists(os.path.join(self.home, "ledger.db")))

    def test_init_is_idempotent(self):
        self.ok("init")
        salt = pathlib.Path(self.home, "salt").read_text()
        self.ok("init")
        self.assertEqual(pathlib.Path(self.home, "salt").read_text(), salt)

    def test_database_file_is_private(self):
        self.ok("init")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.home, "ledger.db")).st_mode), 0o600)

    def test_plain_text_output_does_not_crash(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["init"]), 0)
            self.assertEqual(cli.main(["bank", "list"]), 0)
            self.assertEqual(cli.main(["spend"]), 0)
        self.assertIn("migrations_applied", out.getvalue())
        self.assertIn("axis", out.getvalue())

    def test_plain_text_counts_are_not_shown_as_money(self):
        self.ok("init")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["ingest", "/nonexistent.json", "--account", "x"])
            cli.main(["link", "--today", "2026-11-30"])
        self.assertIn("confirmed: 0", out.getvalue())
        self.assertNotIn("₹", out.getvalue())

    def test_common_banks_are_seeded(self):
        self.ok("init")
        banks = {b["bank_id"] for b in self.ok("bank", "list")["banks"]}
        self.assertTrue({"axis", "hdfc", "icici", "sbi", "kotak"} <= banks)


class Flow(CliCase):
    def setUp(self):
        super().setUp()
        self.ok("init")
        self.asha = self.ok("user", "add", "Asha Test")["user_id"]
        self.ravi = self.ok("user", "add", "Ravi Test")["user_id"]
        self.acc = self.ok("account", "add", "--user", self.asha, "--bank", "axis", "--last4", "XXXX0001")["account_id"]

    def test_account_keeps_last4_only(self):
        accounts = self.ok("account", "list")["accounts"]
        self.assertEqual([a["last4"] for a in accounts], ["0001"])

    def test_group_sharing_rules_are_enforced(self):
        g = self.ok("group", "create", "Home", "--owner", self.asha)["group_id"]
        self.ok("group", "join", g, "--user", self.ravi)
        code, data = self.run_cli("group", "share", g, "--account", self.acc, "--user", self.ravi)
        self.assertEqual(code, 1)
        self.assertIn("own accounts", data["error"])
        self.ok("group", "share", g, "--account", self.acc, "--user", self.asha)
        [grp] = self.ok("group", "list")["groups"]
        self.assertEqual((grp["members"], grp["shared_accounts"]), (2, 1))

    def test_ingest_tag_and_spend(self):
        rows = os.path.join(self.tmp, "rows.json")
        with open(rows, "w") as f:
            json.dump({"rows": [
                {"tx_date": "01-11-2026", "amount": "-40.00", "narration": "UPI/Tea", "balance": "960"},
                {"tx_date": "02-11-2026", "amount": "-1,200.00", "narration": "UPI/Shop A", "balance": "-240"},
            ]}, f)
        self.assertEqual(self.ok("ingest", rows, "--account", self.acc), {"inserted": 2, "skipped": 0})
        self.assertEqual(self.ok("ingest", rows, "--account", self.acc), {"inserted": 0, "skipped": 2})
        code, data = self.run_cli("pending", "--limit", "10")
        self.assertEqual(code, 2)
        pend = data["rows"]
        self.assertEqual(len(pend), 2)
        batch = os.path.join(self.tmp, "batch.json")
        with open(batch, "w") as f:
            json.dump({"items": [{"tx_id": pend[0]["tx_id"], "tags": ["dining"], "summary": "Tea",
                                  "source": "model", "confidence": 0.9, "reason": "tea"}]}, f)
        self.assertEqual(self.ok("apply", batch), {"applied": 1})
        spend = self.ok("spend", "--user", self.asha)
        self.assertEqual(spend["by_user"][self.asha], 124000)
        self.assertEqual(spend["by_tag"]["dining"], 4000)

    def test_link_reports_counts(self):
        self.assertEqual(self.ok("link", "--today", "2026-11-30"), {"confirmed": 0, "proposed": 0})

    def test_bad_input_gives_json_error_not_traceback(self):
        rows = os.path.join(self.tmp, "bad.json")
        for payload in ({"rows": [{"amount": "-1", "narration": "no date"}]},
                        {"rows": [{"tx_date": "01-11-2026", "amount": "Infinity", "narration": "x"}]}):
            with open(rows, "w") as f:
                json.dump(payload, f)
            code, data = self.run_cli("ingest", rows, "--account", self.acc)
            self.assertEqual(code, 1, payload)
            self.assertIn("error", data)
        code, data = self.run_cli("account", "add", "--user", "u_nobody", "--bank", "axis", "--last4", "1234")
        self.assertEqual(code, 1)
        self.assertIn("error", data)

    def test_broken_config_gives_json_error(self):
        with open(os.path.join(self.home, "config.local.toml"), "w") as f:
            f.write("[summarizer\n")
        code, data = self.run_cli("bank", "list")
        self.assertEqual(code, 1)
        self.assertIn("config", data["error"])

    def test_needs_attention_exit_codes(self):
        rows = os.path.join(self.tmp, "rows.json")
        with open(rows, "w") as f:
            json.dump({"rows": [{"tx_date": "01-11-2026", "amount": "-40", "narration": "Tea", "balance": "1"}]}, f)
        self.ok("ingest", rows, "--account", self.acc)
        code, data = self.run_cli("pending")
        self.assertEqual(code, 2)                                   # rows waiting: wake the Summarizer
        self.assertEqual(len(data["rows"]), 1)

    def test_unknown_command_errors(self):
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                cli.main(["nope"])


if __name__ == "__main__":
    unittest.main()


class StatementCommands(CliCase):
    def setUp(self):
        super().setUp()
        self.ok("init")
        asha = self.ok("user", "add", "Asha Test")["user_id"]
        self.acc = self.ok("account", "add", "--user", asha, "--bank", "axis", "--last4", "0001")["account_id"]

    def _file(self, body=b"%PDF-1.4 not really"):
        path = os.path.join(self.tmp, "in.pdf")
        pathlib.Path(path).write_bytes(body)
        return path

    def test_statement_add_and_list(self):
        sid = self.ok("statement", "add", self._file(), "--account", self.acc)["statement_id"]
        listed = self.ok("statement", "list")["statements"]
        self.assertEqual([(s["statement_id"], s["status"]) for s in listed], [(sid, "received")])
        self.assertNotIn("file_path", listed[0])  # paths stay out of agent-visible output

    def test_parse_failure_needs_attention(self):
        self.ok("statement", "add", self._file(), "--account", self.acc)
        code, data = self.run_cli("parse")
        self.assertEqual(code, 2, data)
        self.assertEqual(data["failed"], 1)

    def test_parse_with_nothing_to_do_is_ok(self):
        self.assertEqual(self.ok("parse")["results"], [])

    @unittest.skipUnless(__import__("importlib").util.find_spec("pdfplumber"), "pdf extra not installed")
    def test_layout_of_unreadable_file_is_an_error(self):
        sid = self.ok("statement", "add", self._file(), "--account", self.acc)["statement_id"]
        code, data = self.run_cli("statement", "layout", sid)
        self.assertEqual(code, 1, data)
        self.assertIn("not a readable PDF", data["error"])


class MailCommands(CliCase):
    def setUp(self):
        super().setUp()
        self.ok("init")

    def test_config_set_and_show(self):
        self.ok("config", "set", "mailbox.user", "asha@example.com")
        shown = self.ok("config", "show")
        self.assertEqual(shown["mailbox"]["user"], "asha@example.com")

    def test_config_refuses_a_plain_password(self):
        code, data = self.run_cli("config", "set", "mailbox.password_ref", "hunter2")
        self.assertEqual(code, 1)
        self.assertNotIn("hunter2", data["error"])

    def test_fetch_without_sources_is_ok_and_opens_no_mailbox(self):
        self.assertEqual(self.ok("fetch")["sources"], 0)

    def test_fetch_without_mailbox_user_is_an_error(self):
        asha = self.ok("user", "add", "Asha Test")["user_id"]
        acc = self.ok("account", "add", "--user", asha, "--bank", "axis", "--last4", "0001")["account_id"]
        self.ok("source", "add", "--account", acc, "--method", "email_subscription")
        code, data = self.run_cli("fetch")
        self.assertEqual(code, 1)
        self.assertIn("mailbox.user", data["error"])

    def test_fetch_problems_need_attention(self):
        from hearthledger import mail
        with mock.patch.object(mail, "fetch", return_value={"sources": 1, "messages_matched": 1, "already_seen": 0,
                                                             "new_statements": [], "duplicates": 0,
                                                             "problems": [{"problem": "x"}]}):
            code, _ = self.run_cli("fetch")
        self.assertEqual(code, 2)


class AutoMigrate(CliCase):
    def test_commands_apply_pending_migrations_first(self):
        import sqlite3
        from hearthledger import db
        self.ok("init")
        path = os.path.join(self.home, "ledger.db")
        os.remove(path)
        conn = sqlite3.connect(path)                       # a database left at version 3
        conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        for version, sql in db._migrations():
            if version <= 3:
                conn.executescript(sql)
                conn.execute("INSERT INTO schema_version VALUES (?)", (version,))
        conn.commit()
        conn.close()
        self.ok("user", "list")
        conn = sqlite3.connect(path)
        self.addCleanup(conn.close)
        self.assertTrue(conn.execute("SELECT name FROM sqlite_master WHERE name='mail_seen'").fetchone())
        self.assertEqual(conn.execute("SELECT max(version) FROM schema_version").fetchone()[0],
                         max(v for v, _ in db._migrations()))

class UnexpectedErrors(CliCase):
    def test_unexpected_exception_is_json_without_its_text(self):
        self.ok("init")
        with mock.patch("hearthledger.cli._dispatch", side_effect=RuntimeError("detail from an email")):
            code, data = self.run_cli("user", "list")
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError", data["error"])
        self.assertNotIn("detail from an email", data["error"])


class SummarizerCommands(Flow):
    def ingest(self, *rows):
        path = os.path.join(self.tmp, "rows.json")
        with open(path, "w") as f:
            json.dump({"rows": list(rows)}, f)
        self.ok("ingest", path, "--account", self.acc)

    def apply(self, items):
        path = os.path.join(self.tmp, "batch.json")
        with open(path, "w") as f:
            json.dump({"items": items}, f)
        self.ok("apply", path)

    def test_tag_auto_then_pending_with_hints(self):
        self.ingest({"tx_date": "01-11-2026", "amount": "12.00", "narration": "Int.Pd", "channel": "interest"},
                    {"tx_date": "02-11-2026", "amount": "-40.00", "narration": "UPI/Tea"})
        code, data = self.run_cli("tag", "auto")
        self.assertEqual((code, data), (2, {"rule": 1, "history": 0, "left": 1}))   # rows left: wake the model
        code, data = self.run_cli("pending")
        self.assertEqual(code, 2)
        [row] = data["rows"]
        self.assertEqual((row["amount"], row["history"]["confirmed_tags"]), ("-40.00", {}))

    def group(self):
        g = self.ok("group", "create", "Home", "--owner", self.asha)["group_id"]
        self.ok("group", "share", g, "--account", self.acc, "--user", self.asha)
        return g

    def test_expire(self):
        self.assertEqual(self.ok("ask", "expire", "--days", "7"), {"expired": 0})

    def test_ask_compose_answer_list_show(self):
        g = self.group()
        self.ingest({"tx_date": "02-11-2026", "amount": "-40.00", "narration": "UPI/Tea"})
        code, data = self.run_cli("pending")
        tx = data["rows"][0]["tx_id"]
        self.apply([{"tx_id": tx, "tags": ["other"], "source": "model", "confidence": 0.2}])
        q = self.ok("ask", "compose", "--user", self.asha, "--group", g)
        self.assertEqual(q["items"][0]["tx_id"], tx)
        self.assertIn("1.", q["text"])
        self.assertEqual(self.ok("ask", "compose", "--user", self.asha, "--group", g), {"batch_id": None})
        [b] = self.ok("ask", "list", "--open")["batches"]
        self.assertEqual(b["batch_id"], q["batch_id"])
        shown = self.ok("ask", "show", q["batch_id"])
        self.assertIn("Guess", shown["items"][0]["line"])
        code, _ = self.run_cli("ask", "answer", "--batch", q["batch_id"], "--item", "1", "--by", self.ravi,
                               "--tags", "dining")
        self.assertEqual(code, 1)
        self.ok("ask", "answer", "--batch", q["batch_id"], "--item", "1", "--by", self.asha, "--tags", "dining",
                "--summary", "Tea", "--text", "1 dining tea")
        self.assertEqual(self.ok("ask", "list", "--open")["batches"], [])
        code, data = self.run_cli("ask", "cancel", q["batch_id"])
        self.assertEqual(code, 1)
        code, data = self.run_cli("ask", "answer", "--batch", q["batch_id"], "--item", "1", "--by", self.asha, "--keep")
        self.assertEqual(code, 1)

    def test_answer_amount_is_parsed_as_rupees(self):
        code, data = self.run_cli("ask", "answer", "--batch", "q_x", "--item", "1", "--by", self.asha, "--yes",
                                  "--amount", "abc")
        self.assertEqual(code, 1)

    def test_report_month(self):
        self.ingest({"tx_date": "02-11-2026", "amount": "-40.00", "narration": "UPI/Tea"})
        r = self.ok("report", "--month", "2026-11", "--user", self.asha)
        self.assertEqual(r["spend_by_tag"], {"untagged": 4000})
        code, data = self.run_cli("report", "--month", "Nov")
        self.assertEqual(code, 1)
