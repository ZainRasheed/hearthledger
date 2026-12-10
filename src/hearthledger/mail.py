"""Postman: download statement emails' attachments into the statement store (docs/lld.md §3.2).

The mailbox is opened READ-ONLY (EXAMINE) and messages are fetched with BODY.PEEK, so nothing is
deleted, moved, or marked read. The password comes from the keychain entry named in config and is
never logged. Results name statement ids and counts only: no addresses, subjects or message ids.
"""

import datetime
import email
import hashlib
import email.policy
import email.utils
import imaplib
import io
import os
import re
import socket
import ssl
import sqlite3
import tempfile
import zipfile
import zlib

from . import ledger, statements
from .banks import load_profile
from .config import SecretNotFound, resolve_secret

MAX_BYTES = 25 * 1024 * 1024        # per attachment or zip member
MAX_ZIP_MEMBERS = 50
MAX_MESSAGE_BYTES = 60 * 1024 * 1024    # whole email, checked before downloading it
MAX_EMAIL_PDF_BYTES = 100 * 1024 * 1024 # all PDFs taken from one email together
FIRST_RUN_DAYS = 400                # how far back the first fetch looks
OVERLAP_DAYS = 7                    # later fetches re-look this far before the last seen email
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_SEARCH_TOKEN = re.compile(r"^[A-Za-z0-9._@+-]+$")
_SUBJECT_WORDS = re.compile(r"^[A-Za-z0-9 ._:-]{1,64}$")
_UID = re.compile(rb"\bUID (\d+)")
_SIZE = re.compile(rb"RFC822\.SIZE (\d+)")
_GOOD_MSGID = re.compile(r"^<[^<>\s@]+@[^<>\s@]+>$")
_HEADER_FIELDS = "(UID RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID AUTHENTICATION-RESULTS)])"
GMAIL_AUTHSERV_ID = "mx.google.com"
HEADER_BATCH = 200
CONNECT_TIMEOUT = 10                # per address; a dead IPv6 route must not cost a minute each


class MailboxError(ledger.LedgerError):
    """Mailbox can't be used (config, keychain, login, network). Message is safe to show."""


def _connect(host, port, timeout, resolver=socket.getaddrinfo, socket_factory=socket.socket):
    """Connect trying IPv4 addresses before IPv6, each with a short connect timeout."""
    addrs = resolver(host, port, 0, socket.SOCK_STREAM)
    addrs = sorted(addrs, key=lambda a: a[0] != socket.AF_INET)
    last = OSError(f"no addresses for {host}")
    for family, kind, proto, _, addr in addrs:
        sock = socket_factory(family, kind, proto)
        try:
            sock.settimeout(min(CONNECT_TIMEOUT, timeout))
            sock.connect(addr)
            sock.settimeout(timeout)
            return sock
        except OSError as e:
            last = e
            sock.close()
    raise last


class _IMAP4_SSL(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        sock = _connect(self.host, self.port, timeout if timeout is not None else 60)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


class ImapMailbox:
    def __init__(self, imap, folder):
        self._imap = imap
        typ, _ = imap.select(folder, readonly=True)
        if typ != "OK":
            raise MailboxError(f"mailbox folder {folder!r} not found")

    def search(self, since, sender, subject=None):
        """Server-side search: since date, sender (substring), and optional subject words. The exact
        domain and subject regex are checked afterwards on each header."""
        if not _SEARCH_TOKEN.match(sender):
            raise MailboxError("sender filter may only contain letters, digits and . _ @ + -")
        if subject is not None and not _SUBJECT_WORDS.match(subject):
            raise MailboxError("subject_search may only contain letters, digits, spaces and . _ : -")
        date = f"{since.day:02d}-{_MONTHS[since.month - 1]}-{since.year}"
        criteria = ["SINCE", date, "FROM", f'"{sender}"'] + (["SUBJECT", f'"{subject}"'] if subject else [])
        typ, data = self._imap.uid("SEARCH", *criteria)
        if typ != "OK":
            raise MailboxError("mailbox search failed")
        return [x.decode() if isinstance(x, bytes) else str(x) for x in (data[0] or b"").split()]

    def _fetch(self, uid, what):
        typ, data = self._imap.uid("FETCH", uid, what)
        if typ != "OK":
            raise MailboxError("mailbox fetch failed")
        for item in data:
            if isinstance(item, tuple) and len(item) > 1:
                return item[1]
        return b""

    def headers_many(self, uids, batch=HEADER_BATCH):
        """Headers and sizes for many messages, a batch per round trip. Returns {uid: (message, size)}.
        UID and RFC822.SIZE may come before or after the header literal, depending on the server."""
        out = {}
        uids = list(uids)
        for i in range(0, len(uids), batch):
            chunk = uids[i:i + batch]
            typ, data = self._imap.uid("FETCH", ",".join(chunk), _HEADER_FIELDS)
            if typ != "OK":
                raise MailboxError("mailbox fetch failed")
            pending = None
            for item in data:
                if isinstance(item, tuple) and len(item) > 1:
                    if pending:
                        self._keep(out, *pending)
                    pending = [item[0] or b"", item[1]]
                elif isinstance(item, bytes) and pending:
                    pending[0] += b" " + item
                    self._keep(out, *pending)
                    pending = None
            if pending:
                self._keep(out, *pending)
        return out

    @staticmethod
    def _keep(out, meta, body):
        uid, size = _UID.search(meta), _SIZE.search(meta)
        if uid:
            out[uid.group(1).decode()] = (email.message_from_bytes(body, policy=email.policy.default),
                                          int(size.group(1)) if size else None)

    def message(self, uid):
        return self._fetch(uid, "(BODY.PEEK[])")

    def close(self):
        try:
            self._imap.logout()
        except Exception:
            pass


def _logout(imap):
    try:
        imap.logout()
    except Exception:
        pass


def open_mailbox(cfg, secret_resolver=resolve_secret, imap_class=_IMAP4_SSL):
    mb = cfg.data["mailbox"]
    if not mb.get("user"):
        raise MailboxError("no mailbox user configured: run `hearthledger config set mailbox.user <address>`")
    ref = mb.get("password_ref") or ""
    service = ref.split(":", 1)[-1]
    try:
        password = secret_resolver(ref)
    except SecretNotFound:
        raise MailboxError(f"no app password in keychain entry '{service}'. Add it yourself with: "
                           f"security add-generic-password -U -s {service} -a <your address> -w") from None
    try:
        imap = imap_class(mb["host"], int(mb.get("port", 993)), ssl_context=ssl.create_default_context(),
                          timeout=60)
    except (OSError, imaplib.IMAP4.error) as e:
        raise MailboxError(f"could not reach {mb['host']} ({type(e).__name__})") from None
    try:
        imap.login(mb["user"], password)
    except imaplib.IMAP4.error:
        _logout(imap)
        raise MailboxError(f"mailbox login failed. Check the app password in keychain entry '{service}' "
                           "(Gmail needs an app password, not your normal password).") from None
    except Exception as e:                      # never let the error text (which may quote it) out
        _logout(imap)
        raise MailboxError(f"mailbox login failed ({type(e).__name__}). Check the app password in keychain "
                           f"entry '{service}'.") from None
    finally:
        del password
    return ImapMailbox(imap, mb.get("folder") or "INBOX")


# ------------------------------------------------------------------ matching and extraction

def _addr(from_header):
    return email.utils.parseaddr(str(from_header or ""))[1].lower()


def _dom_ok(dom, domains):
    return bool(dom) and any(dom == d or dom.endswith("." + d) for d in domains)


def _domain_ok(from_header, domains):
    return _dom_ok(_addr(from_header).rpartition("@")[2], domains)


def _authenticated(hdr, domains, authserv_id):
    """Trust only the TOPMOST Authentication-Results header: the receiving server adds it last, so
    anything below it may have been written by the sender. It must come from `authserv_id` (when set)
    and show DKIM or DMARC pass for one of the bank's domains."""
    found = hdr.get_all("Authentication-Results") or []
    if not found:
        return False
    serv, _, rest = " ".join(str(found[0]).split()).partition(";")
    if authserv_id and (serv.split() or [""])[0].lower() != authserv_id.lower():
        return False
    for clause in rest.lower().split(";"):
        m = re.match(r"\s*(dkim|dmarc)\s*=\s*pass\b(.*)", clause)
        if m and any(_dom_ok(d, domains) for _, d in re.findall(r"header\.(d|i|from)\s*=\s*@?([a-z0-9.-]+)", m.group(2))):
            return True
    return False


class _Rules:
    """One source's email rules: senders (domains, or full addresses) and a subject regex."""

    def __init__(self, src, profile):
        sender = (src["sender"] or "").strip().lower()
        self.senders = [sender] if sender else [d.lower() for d in profile.email_senders]
        subject_re = src["subject_re"] or profile.email_subject_regex
        if not self.senders or not subject_re:
            raise ValueError(f"no email rules for {src['bank_id']} (profile [email] or source sender/subject_re)")
        try:
            self.subject = re.compile(subject_re, re.IGNORECASE)
        except re.error:
            raise ValueError("the subject regex for this source is invalid") from None
        self.search_subject = None if src["subject_re"] else profile.email_subject_search
        self.domains = [s.rpartition("@")[2] for s in self.senders]

    def sender_ok(self, from_header):
        addr = _addr(from_header)
        return any(addr == s if "@" in s else _dom_ok(addr.rpartition("@")[2], [s]) for s in self.senders)

    def matches(self, hdr):
        return self.sender_ok(hdr["From"]) and bool(self.subject.search(str(hdr["Subject"] or "")))


def _leaf_parts(msg):
    for part in msg.walk():                 # descends into nested multiparts and forwarded emails
        if not part.is_multipart():
            yield part


def _attachments(msg, max_bytes):
    """Yield (pdf_bytes, None) or (None, problem) for each statement-like attachment."""
    for part in _leaf_parts(msg):
        name = (part.get_filename() or "").lower()
        ctype = part.get_content_type()
        is_pdf, is_zip = name.endswith(".pdf") or ctype == "application/pdf", \
            name.endswith(".zip") or ctype in ("application/zip", "application/x-zip-compressed")
        if not (is_pdf or is_zip):
            continue
        data = part.get_payload(decode=True) or b""
        if len(data) > max_bytes:
            yield None, f"attachment too large ({len(data) // 1024} KB)"
        elif is_pdf:
            yield (data, None) if data.startswith(b"%PDF-") else (None, "attachment named .pdf is not a PDF")
        else:
            yield from _zip_members(data, max_bytes)


def _zip_members(data, max_bytes):
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, EOFError):
        yield None, "zip attachment is not a readable zip"
        return
    members = [i for i in z.infolist() if not i.is_dir() and i.filename.lower().endswith(".pdf")]
    if len(members) > MAX_ZIP_MEMBERS:
        yield None, f"zip has more than {MAX_ZIP_MEMBERS} PDFs"
        return
    for info in members:
        if info.flag_bits & 0x1:
            yield None, "zip is password-protected; open it yourself and add the PDF with `statement add`"
            continue
        if info.file_size > max_bytes:
            yield None, f"zip member too large ({info.file_size // 1024} KB)"
            continue
        try:
            with z.open(info) as f:
                body = f.read(max_bytes + 1)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, ValueError, zlib.error):
            yield None, "a file in the zip could not be read"     # never echo the member's name
            continue
        if len(body) > max_bytes:
            yield None, "zip member too large"
        elif not body.startswith(b"%PDF-"):
            yield None, "zip member named .pdf is not a PDF"
        else:
            yield body, None


def _msg_date(hdr):
    try:
        d = email.utils.parsedate_to_datetime(str(hdr["Date"]))
        return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _msgid(hdr):
    """Message-ID if it looks real, else a stable stand-in made from a hash of date, sender and subject."""
    raw = str(hdr["Message-ID"] or "").strip()
    if _GOOD_MSGID.match(raw):
        return raw
    digest = hashlib.sha256("|".join(str(hdr[h] or "") for h in ("Date", "From", "Subject")).encode()).hexdigest()
    return f"<no-id-{digest[:24]}>"


def _store_pdf(conn, cfg, account_id, data, actor, source_id, msgid):
    tmpdir = os.path.join(cfg.home, "tmp")
    os.makedirs(tmpdir, mode=0o700, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=tmpdir, suffix=".pdf")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return statements.add_statement(conn, cfg, account_id, path, actor=actor, source_id=source_id,
                                        email_msgid=msgid)
    finally:
        os.unlink(path)


# ------------------------------------------------------------------ fetch

# Errors that mean the mailbox or database is unusable right now: stop the run and mark nothing, so the
# next run retries. Anything else is about one email: report it and move on.
_TRANSIENT = (MailboxError, OSError, sqlite3.OperationalError, imaplib.IMAP4.error)


def fetch(conn, cfg, actor, account_id=None, since=None, mailbox=None, profile_loader=load_profile,
          max_bytes=MAX_BYTES, dry_run=False, recheck=False, today=None):
    every = conn.execute(
        "SELECT s.source_id, s.account_id, s.sender, s.subject_re, s.last_seen_at, a.bank_id "
        "FROM statement_sources s JOIN bank_accounts a USING (account_id) "
        "WHERE s.method='email_subscription' ORDER BY s.source_id").fetchall()
    sources = [s for s in every if account_id is None or s["account_id"] == account_id]
    result = {"sources": len(sources), "messages_matched": 0, "already_seen": 0, "new_statements": [],
              "duplicates": 0, "problems": []}
    if not sources:
        return result
    rules = {}
    for src in every:                       # all sources, so an email two accounts' rules match is caught
        try:
            profile = profile_loader(src["bank_id"], extra_dirs=[os.path.join(cfg.home, "banks")])
            rules[src["source_id"]] = _Rules(src, profile)
        except KeyError:
            rules[src["source_id"]] = f"no bank profile for {src['bank_id']}"
        except ValueError as e:
            rules[src["source_id"]] = str(e)
    mb = cfg.data.get("mailbox", {})
    authserv = mb.get("authserv_id") or (GMAIL_AUTHSERV_ID if mb.get("host") == "imap.gmail.com" else "")
    today = today or datetime.date.today()
    box = mailbox or open_mailbox(cfg)
    try:
        for src in sources:
            if isinstance(rules[src["source_id"]], str):
                result["problems"].append({"source_id": src["source_id"], "email_date": None,
                                           "problem": rules[src["source_id"]]})
                continue
            _fetch_source(conn, cfg, actor, src, rules, authserv, box, max_bytes, dry_run, recheck,
                          since, today, result)
    finally:
        box.close()
    return result


def _fetch_source(conn, cfg, actor, src, rules, authserv, box, max_bytes, dry_run, recheck, since, today, result):
    sid = src["source_id"]
    mine = rules[sid]

    def problem(text, when=None):
        result["problems"].append({"source_id": sid, "email_date": when, "problem": text})

    if since is None:
        if src["last_seen_at"]:
            since = datetime.date.fromisoformat(src["last_seen_at"][:10]) - datetime.timedelta(days=OVERLAP_DAYS)
        else:
            since = today - datetime.timedelta(days=FIRST_RUN_DAYS)
    cap = datetime.datetime.combine(today, datetime.time(23, 59, 59), tzinfo=datetime.timezone.utc)

    uids = []
    for sender in mine.senders:
        uids += [u for u in box.search(since, sender, mine.search_subject) if u not in uids]
    headers = box.headers_many(uids) if uids else {}
    missing = [u for u in uids if u not in headers]
    if missing:
        problem(f"the mail server returned no headers for {len(missing)} message(s)")
    latest = None
    for uid in uids:
        if uid not in headers:
            continue
        hdr, size = headers[uid]
        if not mine.matches(hdr):
            continue
        result["messages_matched"] += 1
        when = _msg_date(hdr)
        day = when.date().isoformat() if when else None
        msgid = _msgid(hdr)
        if not recheck and conn.execute("SELECT 1 FROM mail_seen WHERE msgid=? AND source_id=?",
                                        (msgid, sid)).fetchone():
            result["already_seen"] += 1
            continue
        if dry_run:
            continue
        if when:
            when = min(when, cap)           # a future Date header must not push the window past today
            latest = when if latest is None or when > latest else latest
        others = sorted(o for o, r in rules.items() if o != sid and not isinstance(r, str) and r.matches(hdr))
        if not _authenticated(hdr, mine.domains, authserv):
            problem("statement-looking email failed sender authentication (DKIM/DMARC); ignored", day)
            outcome = "problem"
        elif others:
            problem(f"this email matches the email rules of more than one account ({', '.join([sid] + others)}); "
                    "give each source its own --subject-re", day)
            outcome = "problem"
        elif size and size > MAX_MESSAGE_BYTES:
            problem(f"email too large ({size // (1024 * 1024)} MB); not downloaded", day)
            outcome = "problem"
        else:
            try:
                outcome = _take_attachments(conn, cfg, actor, src, box, uid, msgid, max_bytes, day, problem, result)
            except _TRANSIENT:
                raise
            except ledger.LedgerError as e:
                problem(f"could not store this email's statement: {e}", day)
                outcome = "problem"
            except Exception as e:
                problem(f"could not read this email ({type(e).__name__})", day)
                outcome = "problem"
        conn.execute("INSERT INTO mail_seen (msgid, source_id, outcome) VALUES (?,?,?) "
                     "ON CONFLICT(msgid, source_id) DO UPDATE SET outcome=excluded.outcome, seen_at=excluded.seen_at",
                     (msgid, sid, outcome))
    if latest and not dry_run:
        conn.execute("UPDATE statement_sources SET last_seen_at=max(coalesce(last_seen_at, ''), ?) "
                     "WHERE source_id=?", (latest.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), sid))


def _take_attachments(conn, cfg, actor, src, box, uid, msgid, max_bytes, day, problem, result):
    """Store every statement PDF in one email. Returns the email's outcome for mail_seen."""
    msg = email.message_from_bytes(box.message(uid), policy=email.policy.default)
    outcome, found, issues, total = "problem", False, 0, 0
    for data, issue in _attachments(msg, max_bytes):
        if issue:
            problem(issue, day)
            issues += 1
            continue
        total += len(data)
        if total > MAX_EMAIL_PDF_BYTES:
            problem(f"this email's PDFs are over {MAX_EMAIL_PDF_BYTES // (1024 * 1024)} MB in total; stopped", day)
            return "problem"
        found = True
        res = _store_pdf(conn, cfg, src["account_id"], data, actor, src["source_id"], msgid)
        if res["duplicate"]:
            result["duplicates"] += 1
            outcome = "duplicate" if outcome != "stored" else outcome
        else:
            result["new_statements"].append(res["statement_id"])
            outcome = "stored"
    if not found and not issues:
        problem("no statement attachment", day)
    return outcome
