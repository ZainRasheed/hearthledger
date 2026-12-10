import os
import tempfile
import unittest

from hearthledger import config


class Load(unittest.TestCase):
    def test_defaults_when_no_file(self):
        with tempfile.TemporaryDirectory() as home:
            cfg = config.load(home)
            self.assertEqual(cfg.db_path, os.path.join(home, "ledger.db"))
            self.assertEqual(cfg.data["summarizer"]["batch_size"], 25)

    def test_file_overrides_defaults(self):
        with tempfile.TemporaryDirectory() as home:
            with open(os.path.join(home, "config.local.toml"), "w") as f:
                f.write('[summarizer]\nbatch_size = 10\n')
            cfg = config.load(home)
            self.assertEqual(cfg.data["summarizer"]["batch_size"], 10)
            self.assertEqual(cfg.data["summarizer"]["ask_below_confidence"], 0.6)


class ResolveSecret(unittest.TestCase):
    def test_keychain_ref_calls_security_with_service(self):
        calls = []

        def runner(args):
            calls.append(args)
            return "s3cret\n"

        self.assertEqual(config.resolve_secret("keychain:hl-test", runner=runner), "s3cret")
        self.assertEqual(calls[0][:3], ["security", "find-generic-password", "-s"])
        self.assertIn("hl-test", calls[0])

    def test_service_names_that_look_like_options_are_refused(self):
        for bad in ("keychain:-w", "keychain:a b", "keychain:x;rm", "keychain:" + "a" * 80):
            with self.assertRaises(ValueError, msg=bad):
                config.resolve_secret(bad, runner=lambda args: "never")

    def test_plain_values_are_refused(self):
        with self.assertRaises(ValueError):
            config.resolve_secret("hunter2")

    def test_missing_entry_raises_without_value(self):
        def runner(args):
            raise config.SecretNotFound(args[3])

        with self.assertRaises(config.SecretNotFound):
            config.resolve_secret("keychain:missing", runner=runner)


if __name__ == "__main__":
    unittest.main()


class SetValue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name

    def test_set_writes_private_file_and_round_trips(self):
        config.set_value(self.home, "mailbox.user", "asha@example.com")
        config.set_value(self.home, "mailbox.port", "993")
        config.set_value(self.home, "banks.axis.pdf_password_ref", "keychain:my-axis")
        path = os.path.join(self.home, "config.local.toml")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        cfg = config.load(self.home)
        self.assertEqual(cfg.data["mailbox"]["user"], "asha@example.com")
        self.assertEqual(cfg.data["mailbox"]["port"], 993)
        self.assertEqual(cfg.data["banks"]["axis"]["pdf_password_ref"], "keychain:my-axis")
        self.assertEqual(cfg.data["summarizer"]["batch_size"], 25)

    def test_existing_values_are_kept(self):
        with open(os.path.join(self.home, "config.local.toml"), "w") as f:
            f.write('[summarizer]\nbatch_size = 10\n')
        config.set_value(self.home, "mailbox.folder", "INBOX")
        self.assertEqual(config.load(self.home).data["summarizer"]["batch_size"], 10)

    def path(self):
        return os.path.join(self.home, "config.local.toml")

    def test_unicode_values_and_quoted_keys_stay_valid_toml(self):
        with open(self.path(), "w") as f:
            f.write('[banks."my bank"]\npdf_password_ref = "keychain:x"\n\n[[extra]]\nname = "a"\n')
        config.set_value(self.home, "mailbox.folder", "Bank 📥 \"stmts\"")
        data = config.load(self.home).data
        self.assertEqual(data["mailbox"]["folder"], 'Bank 📥 "stmts"')
        self.assertEqual(data["banks"]["my bank"]["pdf_password_ref"], "keychain:x")
        self.assertEqual(data["extra"], [{"name": "a"}])

    def test_values_toml_cannot_hold_are_refused_and_file_untouched(self):
        config.set_value(self.home, "linker.confirm_at", "0.9")
        before = open(self.path()).read()
        for key, value in (("linker.confirm_at", "nan"), ("linker.confirm_at", "inf"),
                           ("mailbox.folder", "INBOX\r\nA1 DELETE x"), ("mailbox.user", "a\x00b")):
            with self.assertRaises(ValueError):
                config.set_value(self.home, key, value)
        self.assertEqual(open(self.path()).read(), before)

    def test_existing_file_that_cannot_be_rewritten_safely_is_left_alone(self):
        with open(self.path(), "w") as f:
            f.write("[schedule]\nstart = 2026-01-01\n")
        with self.assertRaises(ValueError):
            config.set_value(self.home, "mailbox.folder", "INBOX")
        self.assertIn("2026-01-01", open(self.path()).read())

    def test_mailbox_host_only_known_providers(self):
        config.set_value(self.home, "mailbox.host", "outlook.office365.com")
        with self.assertRaises(ValueError) as cm:
            config.set_value(self.home, "mailbox.host", "imap.evil.test")
        self.assertIn("config.local.toml", str(cm.exception))
        self.assertEqual(config.load(self.home).data["mailbox"]["host"], "outlook.office365.com")

    def test_only_known_keys_can_be_set(self):
        for key in ("mailbox.password", "linker.confirm_at.x", "banks.axis.password", "foo"):
            with self.assertRaises(ValueError, msg=key):
                config.set_value(self.home, key, "x")

    def test_password_refs_must_be_keychain_refs(self):
        with self.assertRaises(ValueError):
            config.set_value(self.home, "mailbox.password_ref", "hunter2")

    def test_values_with_quotes_are_escaped_and_newlines_refused(self):
        config.set_value(self.home, "mailbox.folder", 'In"box [evil] = 1')
        self.assertEqual(config.load(self.home).data["mailbox"]["folder"], 'In"box [evil] = 1')
        with self.assertRaises(ValueError):
            config.set_value(self.home, "mailbox.folder", 'In"box\n[evil]')
