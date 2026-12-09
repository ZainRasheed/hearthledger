"""Mailbox fetch against a fake mailbox. Synthetic emails only."""

import datetime
import email
import email.policy
import email.utils
import io
import sqlite3
import os
import tempfile
import unittest
import zipfile
from unittest import mock
from email.message import EmailMessage

from hearthledger import config, ledger, mail, statements
from hearthledger.banks import Profile
from tests.fixtures.household import household, new_db

PDF = b"%PDF-1.4 synthetic statement "
SENDER = "Test Bank <statements@example.com>"
AUTH_OK = "mx.example.net; dkim=pass header.i=@example.com header.s=s1; spf=pass; dmarc=pass header.from=example.com"


def make_email(msgid, subject="Test Bank Statement for October 2026", sender=SENDER,
               attachments=(("stmt.pdf", PDF + b"1"),), date="Fri, 02 Oct 2026 09:00:00 +0530",
               auth=(AUTH_OK,)):
    m = EmailMessage()
    for a in auth:
        m["Authentication-Results"] = a
    m["From"], m["Subject"], m["Message-ID"], m["Date"] = sender, subject, msgid, date
    m.set_content("Please find your statement attached.")
    for name, data in attachments:
        maintype, subtype = ("application", "zip") if name.endswith(".zip") else ("application", "pdf")
        m.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return m.as_bytes()


def make_zip(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members:
            z.writestr(name, data)
    return buf.getvalue()


class FakeMailbox:
    def __init__(self, messages):
        self.messages = messages          # list of raw bytes
        self.searches, self.closed, self.fetched = [], False, []

    def search(self, since, sender, subject=None):
        self.searches.append((since, sender, subject))
        return [str(i) for i, raw in enumerate(self.messages, 1)
                if sender in email.message_from_bytes(raw)["From"]
                and (subject is None or subject.lower() in email.message_from_bytes(raw)["Subject"].lower())]

    def headers_many(self, uids):
        self.header_batches = getattr(self, "header_batches", []) + [list(uids)]
        return {u: (email.message_from_bytes(self.messages[int(u) - 1]), len(self.messages[int(u) - 1]))
                for u in uids if u not in getattr(self, "drop_headers", ())}

    def message(self, uid):
        self.fetched.append(uid)
        return self.messages[int(uid) - 1]

    def close(self):
        self.closed = True


TEST_PROFILE = Profile.from_dict({
    "bank_id": "axis", "name": "Test Bank", "detect": {"any_text": ["test bank"]},
    "email": {"sender_domains": ["example.com"], "subject_regex": "statement", "subject_search": "Statement"},
    "table": {"columns": {"date": ["date"], "narration": ["details"], "debit": ["debit"],
                          "credit": ["credit"], "balance": ["balance"]}},
})


class FetchCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = config.Config(home=tmp.name, data=config.load(tmp.name).data)
        self.cfg.data["mailbox"]["user"] = "asha@example.com"
        self.cfg.data["mailbox"]["authserv_id"] = "mx.example.net"
        self.conn = new_db()
        self.addCleanup(self.conn.close)
        self.h = household(self.conn)
        self.src = ledger.add_source(self.conn, self.h["asha_axis"], "email_subscription", actor="test")

    def fetch(self, box, **kw):
        return mail.fetch(self.conn, self.cfg, actor="test", mailbox=box,
                          profile_loader=lambda bank_id, extra_dirs=None: TEST_PROFILE, **kw)


class Fetch(FetchCase):
    def test_new_statement_is_stored_with_its_source_and_message_id(self):
        box = FakeMailbox([make_email("<m1@example.com>")])
        res = self.fetch(box)
        self.assertEqual(len(res["new_statements"]), 1)
        st = self.conn.execute("SELECT * FROM statements").fetchone()
        self.assertEqual((st["source_id"], st["email_msgid"], st["status"]), (self.src, "<m1@example.com>", "received"))
        self.assertTrue(box.closed)
        self.assertEqual(box.searches[0][1], "example.com")

    def test_second_fetch_does_not_download_seen_messages(self):
        self.fetch(FakeMailbox([make_email("<m1@example.com>")]))
        box = FakeMailbox([make_email("<m1@example.com>")])
        res = self.fetch(box)
        self.assertEqual(res["new_statements"], [])
        self.assertEqual(box.fetched, [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM statements").fetchone()[0], 1)

    def test_same_file_in_two_emails_is_one_statement(self):
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>"), make_email("<m2@example.com>")]))
        self.assertEqual(len(res["new_statements"]), 1)
        self.assertEqual(res["duplicates"], 1)

    def test_subject_and_sender_domain_must_match(self):
        msgs = [make_email("<m1@example.com>", subject="Your monthly offers"),
                make_email("<m2@example.com>", sender="Phish <statements@example.com.evil.test>")]  # gitleaks:allow (synthetic lookalike)
        res = self.fetch(FakeMailbox(msgs))
        self.assertEqual(res["new_statements"], [])

    def test_zip_attachment_yields_its_pdfs_only(self):
        z = make_zip([("a.pdf", PDF + b"a"), ("b.PDF", PDF + b"b"), ("readme.txt", b"hi"), ("../x.pdf", PDF + b"x")])
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>", attachments=(("s.zip", z),))]))
        self.assertEqual(len(res["new_statements"]), 3)

    def test_non_pdf_attachments_are_ignored(self):
        msg = make_email("<m1@example.com>", attachments=(("offer.html", b"<html>"), ("s.pdf", PDF + b"z")))
        self.assertEqual(len(self.fetch(FakeMailbox([msg]))["new_statements"]), 1)

    def test_statement_email_without_a_pdf_is_a_problem(self):
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>", attachments=())]))
        self.assertEqual(res["problems"][0]["problem"], "no statement attachment")

    def test_a_problem_email_is_reported_once_unless_rechecked(self):
        msgs = [make_email("<m1@example.com>", attachments=())]
        self.fetch(FakeMailbox(msgs))
        self.assertEqual(self.fetch(FakeMailbox(msgs))["problems"], [])
        self.assertEqual(len(self.fetch(FakeMailbox(msgs), recheck=True)["problems"]), 1)

    def test_check_only_counts_and_downloads_nothing(self):
        box = FakeMailbox([make_email("<m1@example.com>"), make_email("<m2@example.com>", subject="Offers")])
        res = self.fetch(box, dry_run=True)
        self.assertEqual((res["messages_matched"], res["new_statements"]), (1, []))
        self.assertEqual(box.fetched, [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM statements").fetchone()[0], 0)
        self.assertEqual(len(self.fetch(FakeMailbox(box.messages))["new_statements"]), 1)

    def test_attachment_named_pdf_that_is_not_a_pdf_is_a_problem(self):
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>", attachments=(("s.pdf", b"<html>"),))]))
        self.assertEqual(res["new_statements"], [])
        self.assertIn("not a PDF", res["problems"][0]["problem"])

    def test_oversized_attachment_is_a_problem_not_stored(self):
        big = PDF + b"0" * 200
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>", attachments=(("s.pdf", big),))]),
                         max_bytes=100)
        self.assertEqual(res["new_statements"], [])
        self.assertIn("too large", res["problems"][0]["problem"])

    def test_encrypted_zip_is_a_problem(self):
        z = bytearray(make_zip([("a.pdf", PDF)]))
        z[6] |= 0x1   # general purpose flag: encrypted
        cd = z.rfind(b"PK\x01\x02")
        z[cd + 8] |= 0x1
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>", attachments=(("s.zip", bytes(z)),))]))
        self.assertIn("password", res["problems"][0]["problem"])

    def test_since_and_last_seen(self):
        self.fetch(FakeMailbox([make_email("<m1@example.com>")]))
        last = self.conn.execute("SELECT last_seen_at FROM statement_sources").fetchone()[0]
        self.assertEqual(last[:10], "2026-10-02")
        box = FakeMailbox([])
        self.fetch(box)
        self.assertEqual(box.searches[0][0].isoformat(), "2026-09-25")   # last seen minus 7 days

    def test_search_is_narrowed_by_subject_words_on_the_server(self):
        box = FakeMailbox([make_email("<m1@example.com>"), make_email("<m2@example.com>", subject="Alert: debit")])
        self.fetch(box)
        self.assertEqual(box.searches[0][2], "Statement")
        self.assertEqual(box.header_batches, [["1"]])

    def test_account_filter(self):
        ledger.add_source(self.conn, self.h["ravi_axis"], "email_subscription", actor="test")
        box = FakeMailbox([])
        self.fetch(box, account_id=self.h["ravi_axis"])
        self.assertEqual(len(box.searches), 1)

    def test_output_has_no_addresses_or_subjects(self):
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>", subject="Statement for Asha Test")]))
        text = repr(res)
        for leaked in ("example.com", "Asha", "m1@"):
            self.assertNotIn(leaked, text)

    def test_source_sender_and_subject_override_the_profile(self):
        self.conn.execute("UPDATE statement_sources SET sender='other.example.com', subject_re='e-statement'")
        box = FakeMailbox([])
        self.fetch(box)
        self.assertEqual(box.searches[0][1], "other.example.com")


class ReviewFixes(FetchCase):
    def stored(self):
        return self.conn.execute("SELECT count(*) FROM statements").fetchone()[0]

    def test_an_unreadable_email_does_not_block_the_others(self):
        bad = bytearray(make_zip([("secret-name.pdf", PDF + b"a")]))
        bad[0:4] = b"XXXX"                       # central directory fine, member header broken
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>", attachments=(("s.zip", bytes(bad)),)),
                                      make_email("<m2@example.com>")]))
        self.assertEqual(len(res["new_statements"]), 1)
        self.assertEqual(len(res["problems"]), 1)
        self.assertNotIn("secret-name", str(res))

    def test_unexpected_error_on_one_email_is_a_generic_problem(self):
        real = mail._attachments

        def boom(msg, max_bytes):
            if "m1@" in str(msg["Message-ID"]):
                raise NotImplementedError("compression type 9 in attacker-name.pdf")
            return real(msg, max_bytes)

        with mock.patch.object(mail, "_attachments", boom):
            res = self.fetch(FakeMailbox([make_email("<m1@example.com>"), make_email("<m2@example.com>",
                                          attachments=(("s.pdf", PDF + b"2"),))]))
        self.assertEqual(len(res["new_statements"]), 1)
        self.assertEqual(res["problems"][0]["problem"], "could not read this email (NotImplementedError)")

    def test_file_already_stored_for_another_account_is_a_problem_not_a_crash(self):
        path = os.path.join(self.cfg.home, "x.pdf")
        with open(path, "wb") as f:
            f.write(PDF + b"1")
        statements.add_statement(self.conn, self.cfg, self.h["ravi_axis"], path, actor="test")
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>"),
                                      make_email("<m2@example.com>", attachments=(("s.pdf", PDF + b"2"),))]))
        self.assertEqual(len(res["new_statements"]), 1)
        self.assertEqual(len(res["problems"]), 1)

    def test_invalid_subject_regex_on_a_source_is_a_problem(self):
        self.conn.execute("UPDATE statement_sources SET subject_re='(statement' WHERE source_id=?", (self.src,))
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>")]))
        self.assertIn("subject regex", res["problems"][0]["problem"])

    def test_email_is_seen_only_after_all_its_attachments_are_handled(self):
        msg = make_email("<m1@example.com>", attachments=(("a.pdf", PDF + b"a"), ("b.pdf", PDF + b"b")))
        real, calls = mail._store_pdf, []

        def dies_second_time(*a, **k):
            calls.append(1)
            if len(calls) == 2:
                raise sqlite3.OperationalError("database is locked")
            return real(*a, **k)

        with mock.patch.object(mail, "_store_pdf", dies_second_time):
            with self.assertRaises(sqlite3.OperationalError):
                self.fetch(FakeMailbox([msg]))
        res = self.fetch(FakeMailbox([msg]))
        self.assertEqual((len(res["new_statements"]), res["duplicates"]), (1, 1))
        self.assertEqual(self.stored(), 2)

    def test_email_matching_two_accounts_sources_is_not_guessed(self):
        ledger.add_source(self.conn, self.h["ravi_axis"], "email_subscription", actor="test")
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>")]))
        self.assertEqual(self.stored(), 0)
        self.assertIn("more than one account", res["problems"][0]["problem"])

    def test_sources_told_apart_by_subject_each_get_their_own(self):
        self.conn.execute("UPDATE statement_sources SET subject_re='statement.*asha' WHERE source_id=?", (self.src,))
        ledger.add_source(self.conn, self.h["ravi_axis"], "email_subscription", subject_re="statement.*ravi",
                          actor="test")
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>", subject="Statement for Asha"),
                                      make_email("<m2@example.com>", subject="Statement for Ravi",
                                                 attachments=(("s.pdf", PDF + b"r"),))]))
        self.assertEqual(res["problems"], [])
        rows = dict(self.conn.execute("SELECT email_msgid, account_id FROM statements").fetchall())
        self.assertEqual(rows, {"<m1@example.com>": self.h["asha_axis"], "<m2@example.com>": self.h["ravi_axis"]})

    def test_future_dated_email_does_not_push_the_window_past_today(self):
        self.fetch(FakeMailbox([make_email("<m1@example.com>", date="Mon, 01 Jan 2035 09:00:00 +0000")]),
                   today=datetime.date(2026, 12, 10))
        seen = self.conn.execute("SELECT last_seen_at FROM statement_sources WHERE source_id=?", (self.src,)).fetchone()[0]
        self.assertLessEqual(seen[:10], "2026-12-10")

    def test_sender_must_pass_authentication_by_the_receiving_server(self):
        forged_below = ("mx.example.net; dkim=fail header.d=example.com; dmarc=fail header.from=example.com",
                        AUTH_OK)
        cases = [(), ("mx.example.net; dkim=fail header.d=example.com; dmarc=fail header.from=example.com",),
                 ("mx.evil.test; dkim=pass header.d=example.com; dmarc=pass header.from=example.com",),
                 ("mx.example.net; dkim=pass header.d=evil.test; dmarc=pass header.from=evil.test",),
                 forged_below]
        msgs = [make_email(f"<a{i}@example.com>", auth=a, attachments=(("s.pdf", PDF + str(i).encode()),))
                for i, a in enumerate(cases)]
        res = self.fetch(FakeMailbox(msgs))
        self.assertEqual(self.stored(), 0)
        self.assertEqual(len(res["problems"]), len(cases))
        self.assertIn("authentication", res["problems"][0]["problem"])

    def test_dkim_pass_alone_for_the_domain_is_enough(self):
        msg = make_email("<m1@example.com>", auth=("mx.example.net; dkim=pass header.d=mail.example.com; spf=none",))
        self.assertEqual(len(self.fetch(FakeMailbox([msg]))["new_statements"]), 1)

    def test_pdf_inside_forwarded_or_nested_parts_is_found(self):
        inner = email.message_from_bytes(make_email("<inner@example.com>"), policy=email.policy.default)
        outer = EmailMessage()
        outer["Authentication-Results"] = AUTH_OK
        outer["From"], outer["Subject"], outer["Message-ID"] = SENDER, "Fwd: Statement", "<m1@example.com>"
        outer["Date"] = "Fri, 02 Oct 2026 09:00:00 +0530"
        outer.set_content("forwarded")
        outer.add_attachment(inner)
        res = self.fetch(FakeMailbox([outer.as_bytes()]))
        self.assertEqual(len(res["new_statements"]), 1)

    def test_source_sender_may_be_a_full_address(self):
        self.conn.execute("UPDATE statement_sources SET sender='statements@example.com' WHERE source_id=?", (self.src,))
        res = self.fetch(FakeMailbox([make_email("<m1@example.com>"),
                                      make_email("<m2@example.com>", sender="Promo <offers@example.com>",
                                                 attachments=(("s.pdf", PDF + b"o"),))]))
        self.assertEqual(len(res["new_statements"]), 1)

    def test_oversized_email_is_a_problem_and_not_downloaded(self):
        box = FakeMailbox([make_email("<m1@example.com>")])
        with mock.patch.object(mail, "MAX_MESSAGE_BYTES", 100):
            res = self.fetch(box)
        self.assertEqual(box.fetched, [])
        self.assertIn("too large", res["problems"][0]["problem"])

    def test_emails_without_a_usable_message_id_are_each_handled(self):
        res = self.fetch(FakeMailbox([make_email("<>", attachments=(("s.pdf", PDF + b"1"),)),
                                      make_email("<>", date="Mon, 02 Nov 2026 09:00:00 +0530",
                                                 attachments=(("s.pdf", PDF + b"2"),))]))
        self.assertEqual(len(res["new_statements"]), 2)

    def test_messages_the_server_returned_no_headers_for_are_reported(self):
        box = FakeMailbox([make_email("<m1@example.com>"), make_email("<m2@example.com>")])
        box.drop_headers = {"2"}
        res = self.fetch(box)
        self.assertTrue(any("no headers" in p["problem"] for p in res["problems"]))


class Errors(FetchCase):
    def test_missing_user_says_what_to_set(self):
        self.cfg.data["mailbox"]["user"] = ""
        with self.assertRaises(mail.MailboxError) as cm:
            mail.fetch(self.conn, self.cfg, actor="test")
        self.assertIn("mailbox.user", str(cm.exception))

    def test_missing_password_names_the_keychain_entry(self):
        def resolver(ref):
            raise config.SecretNotFound(ref.split(":", 1)[1])
        with self.assertRaises(mail.MailboxError) as cm:
            mail.open_mailbox(self.cfg, secret_resolver=resolver)
        self.assertIn("hearthledger-mailbox", str(cm.exception))

    def test_login_failure_is_a_mailbox_error_without_the_password(self):
        class BadIMAP:
            def __init__(self, host, port, ssl_context=None, timeout=None):
                pass

            def login(self, user, password):
                import imaplib
                raise imaplib.IMAP4.error(f"AUTHENTICATIONFAILED for {password}")

            def logout(self):
                pass

        with self.assertRaises(mail.MailboxError) as cm:
            mail.open_mailbox(self.cfg, secret_resolver=lambda ref: "s3cret-pw", imap_class=BadIMAP)
        self.assertNotIn("s3cret-pw", str(cm.exception))
        self.assertIn("app password", str(cm.exception))

    def test_any_other_login_error_is_generic(self):
        class OddIMAP(object):
            def __init__(self, *a, **k):
                pass

            def login(self, user, password):
                password.encode("ascii")

            def logout(self):
                pass

        with self.assertRaises(mail.MailboxError) as cm:
            mail.open_mailbox(self.cfg, secret_resolver=lambda ref: "pässword", imap_class=OddIMAP)
        self.assertNotIn("position", str(cm.exception))
        self.assertNotIn("\\xe4", str(cm.exception))


class ImapBatching(unittest.TestCase):
    def test_headers_are_fetched_in_batches_and_keyed_by_uid(self):
        calls = []

        class FakeIMAP:
            def __init__(self, *a, **k):
                pass

            def login(self, u, p):
                pass

            def select(self, folder, readonly=False):
                return "OK", [b"3"]

            def uid(self, cmd, *args):
                calls.append((cmd,) + args)
                uids = args[0].split(",")
                data = []
                for u in uids:
                    data += [(f"{int(u) + 100} (UID {u} BODY[HEADER.FIELDS (FROM)] {{10}}".encode(),
                              f"Subject: s{u}\r\n\r\n".encode()), b")"]
                return "OK", data

            def logout(self):
                pass

        cfg = config.Config(home="/nonexistent", data=config.load("/nonexistent").data)
        cfg.data["mailbox"]["user"] = "asha@example.com"
        box = mail.open_mailbox(cfg, secret_resolver=lambda ref: "pw", imap_class=FakeIMAP)
        got = box.headers_many([str(i) for i in range(1, 251)], batch=100)
        self.assertEqual(len(calls), 3)
        self.assertEqual(str(got["7"][0]["Subject"]), "s7")
        self.assertTrue(all("PEEK" in c[2] for c in calls))

    def test_uid_and_size_after_the_literal_are_found(self):
        class FakeIMAP:
            def __init__(self, *a, **k):
                pass

            def login(self, u, p):
                pass

            def select(self, folder, readonly=False):
                return "OK", [b"2"]

            def uid(self, cmd, *args):
                return "OK", [(b"101 (BODY[HEADER.FIELDS (FROM)] {12}", b"Subject: a\r\n\r\n"), b" UID 7 RFC822.SIZE 4321)",
                              (b"102 (UID 8 RFC822.SIZE 99 BODY[HEADER.FIELDS (FROM)] {12}", b"Subject: b\r\n\r\n"), b")"]

            def logout(self):
                pass

        cfg = config.Config(home="/nonexistent", data=config.load("/nonexistent").data)
        cfg.data["mailbox"]["user"] = "asha@example.com"
        box = mail.open_mailbox(cfg, secret_resolver=lambda ref: "pw", imap_class=FakeIMAP)
        got = box.headers_many(["7", "8"])
        self.assertEqual((str(got["7"][0]["Subject"]), got["7"][1]), ("a", 4321))
        self.assertEqual((str(got["8"][0]["Subject"]), got["8"][1]), ("b", 99))

    def test_subject_words_are_validated_before_searching(self):
        class FakeIMAP:
            def __init__(self, *a, **k):
                pass

            def login(self, u, p):
                pass

            def select(self, folder, readonly=False):
                return "OK", [b"0"]

            def uid(self, cmd, *args):
                return "OK", [b""]

            def logout(self):
                pass

        import datetime
        cfg = config.Config(home="/nonexistent", data=config.load("/nonexistent").data)
        cfg.data["mailbox"]["user"] = "asha@example.com"
        box = mail.open_mailbox(cfg, secret_resolver=lambda ref: "pw", imap_class=FakeIMAP)
        with self.assertRaises(mail.MailboxError):
            box.search(datetime.date(2026, 1, 1), "example.com", subject='x" OR ALL')


class ImapMailboxIsReadOnly(unittest.TestCase):
    def test_select_is_readonly_and_fetch_uses_peek(self):
        calls = []

        class FakeIMAP:
            def __init__(self, *a, **k):
                pass

            def login(self, u, p):
                calls.append(("login", u))

            def select(self, folder, readonly=False):
                calls.append(("select", folder, readonly))
                return "OK", [b"3"]

            def uid(self, cmd, *args):
                calls.append(("uid", cmd) + args)
                if cmd == "SEARCH":
                    return "OK", [b"7 9"]
                return "OK", [(b"7 (BODY[] {3}", b"raw"), b")"]

            def logout(self):
                calls.append(("logout",))

        cfg = config.Config(home="/nonexistent", data=config.load("/nonexistent").data)
        cfg.data["mailbox"]["user"] = "asha@example.com"
        box = mail.open_mailbox(cfg, secret_resolver=lambda ref: "pw", imap_class=FakeIMAP)
        import datetime
        self.assertEqual(box.search(datetime.date(2026, 10, 1), "example.com"), ["7", "9"])
        self.assertEqual(box.message("7"), b"raw")
        box.close()
        self.assertIn(("select", "INBOX", True), calls)
        fetches = [c for c in calls if c[:2] == ("uid", "FETCH")]
        self.assertTrue(fetches and all("PEEK" in c[3] for c in fetches), fetches)
        self.assertFalse([c for c in calls if c[:2] in (("uid", "STORE"), ("uid", "COPY"), ("uid", "MOVE"))])
        search = [c for c in calls if c[:2] == ("uid", "SEARCH")][0]
        self.assertIn('01-Oct-2026', " ".join(map(str, search)))


if __name__ == "__main__":
    unittest.main()


class Connect(unittest.TestCase):
    """IPv6 that silently times out must not cost minutes: IPv4 first, short per-address timeout."""

    def setUp(self):
        import socket
        self.socket = socket
        self.tried = []
        test = self

        class FakeSock:
            def __init__(self, family, kind, proto=0):
                self.family, self.timeouts = family, []

            def settimeout(self, t):
                self.timeouts.append(t)

            def connect(self, addr):
                test.tried.append((self.family, self.timeouts[-1]))
                if addr[0] in test.dead:
                    raise socket.timeout("timed out")

            def close(self):
                pass

        self.FakeSock = FakeSock

    def resolver(self, host, port, family=0, type=0):
        s = self.socket
        return [(s.AF_INET6, s.SOCK_STREAM, 6, "", ("2001:db8::1", port, 0, 0)),
                (s.AF_INET, s.SOCK_STREAM, 6, "", ("192.0.2.1", port))]

    def test_ipv4_is_tried_first_with_a_short_timeout(self):
        self.dead = set()
        sock = mail._connect("imap.example.com", 993, 60, resolver=self.resolver, socket_factory=self.FakeSock)
        self.assertEqual(self.tried, [(self.socket.AF_INET, mail.CONNECT_TIMEOUT)])
        self.assertEqual(sock.timeouts[-1], 60)

    def test_falls_back_to_ipv6_when_ipv4_fails(self):
        self.dead = {"192.0.2.1"}
        mail._connect("imap.example.com", 993, 60, resolver=self.resolver, socket_factory=self.FakeSock)
        self.assertEqual([f for f, _ in self.tried], [self.socket.AF_INET, self.socket.AF_INET6])

    def test_all_addresses_failing_raises_oserror(self):
        self.dead = {"192.0.2.1", "2001:db8::1"}
        with self.assertRaises(OSError):
            mail._connect("imap.example.com", 993, 60, resolver=self.resolver, socket_factory=self.FakeSock)
