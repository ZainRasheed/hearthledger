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
