"""Postman: download statement emails' attachments into the statement store (docs/lld.md §3.2).

The mailbox is opened READ-ONLY (EXAMINE) and messages are fetched with BODY.PEEK, so nothing is
deleted, moved, or marked read. The password comes from the keychain entry named in config and is
never logged. Results name statement ids and counts only: no addresses, subjects or message ids.
"""

import datetime
import email
import email.policy
import email.utils
import imaplib
import io
import os
import re
import socket
import ssl
import tempfile
import zipfile

from . import ledger, statements
from .banks import load_profile
from .config import SecretNotFound, resolve_secret

MAX_BYTES = 25 * 1024 * 1024        # per attachment or zip member
MAX_ZIP_MEMBERS = 50
FIRST_RUN_DAYS = 400                # how far back the first fetch looks
OVERLAP_DAYS = 7                    # later fetches re-look this far before the last seen email
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_SEARCH_TOKEN = re.compile(r"^[A-Za-z0-9._@+-]+$")
_SUBJECT_WORDS = re.compile(r"^[A-Za-z0-9 ._:-]{1,64}$")
_UID = re.compile(rb"UID (\d+)")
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
        """Headers for many messages, a batch per round trip. Returns {uid: message}."""
        out = {}
        uids = list(uids)
        for i in range(0, len(uids), batch):
            chunk = uids[i:i + batch]
            typ, data = self._imap.uid("FETCH", ",".join(chunk),
                                       "(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
            if typ != "OK":
                raise MailboxError("mailbox fetch failed")
            for item in data:
                if isinstance(item, tuple) and len(item) > 1:
                    m = _UID.search(item[0] or b"")
                    if m:
                        out[m.group(1).decode()] = email.message_from_bytes(item[1], policy=email.policy.default)
        return out

    def message(self, uid):
        return self._fetch(uid, "(BODY.PEEK[])")

    def close(self):
        try:
            self._imap.logout()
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
        imap.logout()
        raise MailboxError(f"mailbox login failed. Check the app password in keychain entry '{service}' "
                           "(Gmail needs an app password, not your normal password).") from None
    finally:
        del password
    return ImapMailbox(imap, mb.get("folder") or "INBOX")


# ------------------------------------------------------------------ matching and extraction

def _domain_ok(from_header, domains):
    addr = email.utils.parseaddr(str(from_header or ""))[1].lower()
    dom = addr.rpartition("@")[2]
    return bool(dom) and any(dom == d or dom.endswith("." + d) for d in domains)


def _attachments(msg, max_bytes):
    """Yield (pdf_bytes, None) or (None, problem) for each statement-like attachment."""
    for part in msg.iter_attachments():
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
    except zipfile.BadZipFile:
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
        with z.open(info) as f:
            body = f.read(max_bytes + 1)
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
    except (TypeError, ValueError):
        return None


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

def fetch(conn, cfg, actor, account_id=None, since=None, mailbox=None, profile_loader=load_profile,
          max_bytes=MAX_BYTES, dry_run=False, recheck=False, today=None):
    sources = conn.execute(
        "SELECT s.source_id, s.account_id, s.sender, s.subject_re, s.last_seen_at, a.bank_id "
        "FROM statement_sources s JOIN bank_accounts a USING (account_id) "
        "WHERE s.method='email_subscription' AND (:a IS NULL OR s.account_id=:a) ORDER BY s.source_id",
        {"a": account_id}).fetchall()
    result = {"sources": len(sources), "messages_matched": 0, "already_seen": 0, "new_statements": [],
              "duplicates": 0, "problems": []}
    if not sources:
        return result
    today = today or datetime.date.today()
    box = mailbox or open_mailbox(cfg)
    try:
        for src in sources:
            _fetch_source(conn, cfg, actor, src, box, profile_loader, max_bytes, dry_run, recheck,
                          since, today, result)
    finally:
        box.close()
    return result


def _fetch_source(conn, cfg, actor, src, box, profile_loader, max_bytes, dry_run, recheck, since, today, result):
    def problem(text, when=None):
        result["problems"].append({"source_id": src["source_id"], "email_date": when, "problem": text})

    try:
        profile = profile_loader(src["bank_id"], extra_dirs=[os.path.join(cfg.home, "banks")])
    except KeyError:
        return problem(f"no bank profile for {src['bank_id']}")
    domains = [src["sender"].lower()] if src["sender"] else profile.email_senders
    subject_re = src["subject_re"] or profile.email_subject_regex
    if not domains or not subject_re:
        return problem(f"no email rules for {src['bank_id']} (profile [email] or source sender/subject_re)")
    subject_rx = re.compile(subject_re, re.IGNORECASE)

    if since is None:
        if src["last_seen_at"]:
            since = datetime.date.fromisoformat(src["last_seen_at"][:10]) - datetime.timedelta(days=OVERLAP_DAYS)
        else:
            since = today - datetime.timedelta(days=FIRST_RUN_DAYS)

    uids = []
    for d in domains:
        uids += [u for u in box.search(since, d, profile.email_subject_search if not src["subject_re"] else None)
                 if u not in uids]
    latest = None
    headers = box.headers_many(uids) if uids else {}
    for uid in uids:
        hdr = headers.get(uid)
        if hdr is None or not _domain_ok(hdr["From"], domains) or not subject_rx.search(str(hdr["Subject"] or "")):
            continue
        result["messages_matched"] += 1
        when = _msg_date(hdr)
        day = when.date().isoformat() if when else None
        msgid = str(hdr["Message-ID"] or "").strip() or f"<no-id:{src['source_id']}:{uid}:{day}>"
        seen = conn.execute("SELECT 1 FROM mail_seen WHERE msgid=?", (msgid,)).fetchone() or \
            conn.execute("SELECT 1 FROM statements WHERE email_msgid=?", (msgid,)).fetchone()
        if seen and not recheck:
            result["already_seen"] += 1
            continue
        if dry_run:
            continue
        if when and (latest is None or when > latest):
            latest = when
        msg = email.message_from_bytes(box.message(uid), policy=email.policy.default)
        outcome, found, issues = "problem", False, 0
        for data, issue in _attachments(msg, max_bytes):
            if issue:
                problem(issue, day)
                issues += 1
                continue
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
        conn.execute("INSERT INTO mail_seen (msgid, source_id, outcome) VALUES (?,?,?) "
                     "ON CONFLICT(msgid) DO UPDATE SET outcome=excluded.outcome, seen_at=excluded.seen_at",
                     (msgid, src["source_id"], outcome))
    if latest and not dry_run:
        conn.execute("UPDATE statement_sources SET last_seen_at=max(coalesce(last_seen_at, ''), ?) "
                     "WHERE source_id=?", (latest.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), src["source_id"]))
