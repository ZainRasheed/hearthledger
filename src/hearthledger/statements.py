"""Statement store and parse pipeline (docs/lld.md §3, §6).

add_statement copies a file into ~/.hearthledger/statements/ (dir 700, file 600) keyed by sha256.
parse_statement reads it with the bank's profile, checks balances, and ingests the rows in one
transaction. A statement that fails is marked parse_failed or unbalanced and nothing is ingested.
"""

import hashlib
import os
import tempfile

from . import ledger
from .banks import load_profile
from .config import SecretNotFound, resolve_secret
from .layout import masked_layout
from .pdf import PasswordNeeded, extract_pages
from .statement_parser import ParseError, parse_pages

RETRYABLE = ("received", "parse_failed", "unbalanced")

__all__ = ["add_statement", "list_statements", "parse_statement", "parse_pending", "statement_layout",
           "PasswordNeeded"]


def _private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def add_statement(conn, cfg, account_id, path, actor, source_id=None, email_msgid=None):
    """Copy a statement file into the private store. The hash is taken of the bytes actually stored,
    the database row is written before the file gets its final name, and nothing is left behind on
    failure."""
    acc = conn.execute("SELECT bank_id FROM bank_accounts WHERE account_id=?", (account_id,)).fetchone()
    if acc is None:
        raise ledger.LedgerError(f"unknown account {account_id}")
    folder = os.path.join(cfg.statements_dir, acc["bank_id"], account_id)
    for d in (cfg.statements_dir, os.path.join(cfg.statements_dir, acc["bank_id"]), folder):
        _private_dir(d)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".part")      # created with mode 600
    try:
        h = hashlib.sha256()
        with os.fdopen(fd, "wb") as out, open(path, "rb") as src:
            for chunk in iter(lambda: src.read(1 << 16), b""):
                h.update(chunk)
                out.write(chunk)
        sha = h.hexdigest()
        old = conn.execute("SELECT statement_id, status, account_id FROM statements WHERE file_sha256=?",
                           (sha,)).fetchone()
        if old:
            if old["account_id"] != account_id:
                raise ledger.LedgerError(f"this file is already stored as {old['statement_id']} for another account")
            return {"statement_id": old["statement_id"], "status": old["status"], "duplicate": True}
        ext = os.path.splitext(path)[1].lower() or ".pdf"
        dest = os.path.join(folder, f"{sha[:16]}{ext}")
        sid = ledger._id("st")
        with ledger.transaction(conn):
            conn.execute(
                "INSERT INTO statements (statement_id, account_id, source_id, email_msgid, file_sha256, file_path, "
                "status, received_at) VALUES (?,?,?,?,?,?,'received',?)",
                (sid, account_id, source_id, email_msgid, sha, dest, ledger._now(conn)))
            os.replace(tmp, dest)
        return {"statement_id": sid, "status": "received", "duplicate": False}
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def list_statements(conn, status=None):
    """Agent-visible listing: no file paths."""
    return [dict(r) for r in conn.execute(
        "SELECT statement_id, account_id, period_from, period_to, status, status_detail, received_at, parsed_at "
        "FROM statements WHERE (:s IS NULL OR status = :s) ORDER BY received_at, statement_id", {"s": status})]


def _password_ref(cfg, profile):
    bank_cfg = cfg.data.get("banks", {}).get(profile.bank_id, {})
    return bank_cfg.get("pdf_password_ref") or profile.password_ref


def _read(path, cfg, profile, extractor, secret_resolver):
    try:
        return extractor(path, password=None)
    except PasswordNeeded:
        pass
    ref = _password_ref(cfg, profile)
    if not ref:
        raise ParseError("parse_failed", f"PDF is encrypted and {profile.bank_id} has no pdf_password_ref")
    try:
        password = secret_resolver(ref)
    except SecretNotFound as e:
        raise ParseError("parse_failed", f"PDF is encrypted; add its password to the keychain as '{e}' "
                                         "(see SECURITY.md)") from None
    try:
        return extractor(path, password=password)
    except PasswordNeeded:
        raise ParseError("parse_failed", f"the password in keychain entry '{ref.split(':', 1)[1]}' "
                                         "does not open this PDF") from None


def _counterparty_id(conn, name, kind):
    kind = kind or "unknown"
    row = conn.execute("SELECT counterparty_id FROM counterparties WHERE lower(name)=lower(?) AND kind=?",
                       (name, kind)).fetchone()
    if row:
        return row[0]
    cid = ledger._id("cp")
    conn.execute("INSERT INTO counterparties (counterparty_id, kind, name) VALUES (?,?,?)", (cid, kind, name))
    return cid


def _mark(conn, sid, status, detail):
    conn.execute("UPDATE statements SET status=?, status_detail=?, parsed_at=? WHERE statement_id=?",
                 (status, detail, ledger._now(conn), sid))


def _statement(conn, statement_id):
    st = conn.execute(
        "SELECT s.statement_id, s.account_id, s.file_path, s.status, a.bank_id, a.last4 FROM statements s "
        "JOIN bank_accounts a USING (account_id) WHERE s.statement_id=?", (statement_id,)).fetchone()
    if st is None:
        raise ledger.LedgerError(f"unknown statement {statement_id}")
    return st


def statement_layout(conn, cfg, statement_id, extractor=extract_pages, secret_resolver=resolve_secret):
    """The statement's tables and first lines with names and numbers masked (docs/adding-a-bank.md)."""
    st = _statement(conn, statement_id)
    try:
        profile = load_profile(st["bank_id"], extra_dirs=[os.path.join(cfg.home, "banks")])
    except KeyError:
        profile = None
    try:
        if profile is None:
            pages = extractor(st["file_path"], password=None)
        else:
            pages = _read(st["file_path"], cfg, profile, extractor, secret_resolver)
    except (ParseError, PasswordNeeded) as e:
        return {"statement_id": statement_id, "error": str(e)}
    return {"statement_id": statement_id, "bank_id": st["bank_id"], **masked_layout(pages)}


def parse_statement(conn, cfg, statement_id, actor, extractor=extract_pages, secret_resolver=resolve_secret):
    st = _statement(conn, statement_id)
    if st["status"] not in RETRYABLE:
        raise ledger.LedgerError(f"{statement_id} is already {st['status']}; parsing it again could duplicate rows")
    result = {"statement_id": statement_id, "inserted": 0, "skipped": 0, "detail": None}
    try:
        return {**result, **_parse_and_ingest(conn, cfg, st, actor, extractor, secret_resolver)}
    except ParseError as e:
        kind, detail = e.kind, str(e)
    except Exception as e:  # one bad statement must not block the ones queued after it
        kind, detail = "parse_failed", (f"unexpected {type(e).__name__} while parsing; "
                                        f"retry with `hearthledger parse --statement {statement_id}`")
    _mark(conn, statement_id, kind, detail)
    return {**result, "status": kind, "detail": detail}


def _parse_and_ingest(conn, cfg, st, actor, extractor, secret_resolver):
    try:
        profile = load_profile(st["bank_id"], extra_dirs=[os.path.join(cfg.home, "banks")])
    except KeyError:
        raise ParseError("parse_failed", f"no bank profile for {st['bank_id']}") from None
    pages = _read(st["file_path"], cfg, profile, extractor, secret_resolver)
    if not profile.detects("\n".join(p.text or "" for p in pages)):
        raise ParseError("parse_failed", f"this does not look like a {profile.name} statement")
    parsed = parse_pages(pages, profile)
    if parsed.account_last4 and parsed.account_last4 != st["last4"]:
        raise ParseError("parse_failed", "the account number printed on the statement doesn't end in this "
                                         "account's last 4 digits; was it added under the wrong account?")
    if profile.account_regex and not parsed.account_last4:
        parsed.warnings.append("printed account number not found; account not checked")

    with ledger.transaction(conn):
        rows = []
        for r in parsed.rows:
            cp = _counterparty_id(conn, r["counterparty"], r["counterparty_kind"]) if r["counterparty"] else None
            rows.append({**r, "counterparty_id": cp})
        counts = ledger.ingest_rows(conn, st["account_id"], rows, actor=actor, statement_id=st["statement_id"])
        conn.execute(
            "UPDATE statements SET status='parsed', status_detail=?, period_from=?, period_to=?, "
            "opening_minor=?, closing_minor=?, parsed_at=? WHERE statement_id=?",
            ("; ".join(parsed.warnings) or None, parsed.period_from, parsed.period_to,
             parsed.opening_minor, parsed.closing_minor, ledger._now(conn), st["statement_id"]))
    return {**counts, "status": "parsed", "rows": len(parsed.rows),
            "period_from": parsed.period_from, "period_to": parsed.period_to}


def parse_pending(conn, cfg, actor, retry=False, **kw):
    statuses = RETRYABLE if retry else ("received",)
    ids = [r[0] for r in conn.execute(
        f"SELECT statement_id FROM statements WHERE status IN ({','.join('?' * len(statuses))}) "
        "ORDER BY received_at, statement_id", statuses)]
    return [parse_statement(conn, cfg, sid, actor, **kw) for sid in ids]
