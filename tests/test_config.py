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

    def test_only_known_keys_can_be_set(self):
        for key in ("mailbox.password", "linker.confirm_at.x", "banks.axis.password", "foo"):
            with self.assertRaises(ValueError, msg=key):
                config.set_value(self.home, key, "x")

    def test_password_refs_must_be_keychain_refs(self):
        with self.assertRaises(ValueError):
            config.set_value(self.home, "mailbox.password_ref", "hunter2")

    def test_values_with_quotes_and_newlines_are_escaped(self):
        config.set_value(self.home, "mailbox.folder", 'In"box\n[evil]')
        self.assertEqual(config.load(self.home).data["mailbox"]["folder"], 'In"box\n[evil]')
