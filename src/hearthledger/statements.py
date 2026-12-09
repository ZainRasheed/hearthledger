"""Statement store and parse pipeline (docs/lld.md §3, §6).

add_statement copies a file into ~/.hearthledger/statements/ (dir 700, file 600) keyed by sha256.
parse_statement reads it with the bank's profile, checks balances, and ingests the rows in one
transaction. A statement that fails is marked parse_failed or unbalanced and nothing is ingested.
"""

import hashlib
import os
import shutil

from . import ledger
from .banks import load_profile
from .config import SecretNotFound, resolve_secret
from .layout import masked_layout
from .pdf import PasswordNeeded, extract_pages
from .statement_parser import ParseError, parse_pages

__all__ = ["add_statement", "list_statements", "parse_statement", "parse_pending", "statement_layout",
           "PasswordNeeded"]


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def add_statement(conn, cfg, account_id, path, actor, source_id=None, email_msgid=None):
    acc = conn.execute("SELECT bank_id FROM bank_accounts WHERE account_id=?", (account_id,)).fetchone()
    if acc is None:
        raise ledger.LedgerError(f"unknown account {account_id}")
    sha = _sha256(path)
    old = conn.execute("SELECT statement_id, status FROM statements WHERE file_sha256=?", (sha,)).fetchone()
    if old:
        return {"statement_id": old["statement_id"], "status": old["status"], "duplicate": True}

    folder = os.path.join(cfg.statements_dir, acc["bank_id"], account_id)
    _private_dir(cfg.statements_dir)
    _private_dir(os.path.join(cfg.statements_dir, acc["bank_id"]))
    _private_dir(folder)
    ext = os.path.splitext(path)[1].lower() or ".pdf"
    dest = os.path.join(folder, f"{sha[:16]}{ext}")
    tmp = dest + ".part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as out, open(path, "rb") as src:
        shutil.copyfileobj(src, out)
    os.replace(tmp, dest)

    sid = ledger._id("st")
    conn.execute(
        "INSERT INTO statements (statement_id, account_id, source_id, email_msgid, file_sha256, file_path, "
        "status, received_at) VALUES (?,?,?,?,?,?,'received',?)",
        (sid, account_id, source_id, email_msgid, sha, dest, ledger._now(conn)))
    return {"statement_id": sid, "status": "received", "duplicate": False}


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
        "SELECT s.statement_id, s.account_id, s.file_path, a.bank_id FROM statements s "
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
    result = {"statement_id": statement_id, "inserted": 0, "skipped": 0, "detail": None}
    try:
        profile = load_profile(st["bank_id"], extra_dirs=[os.path.join(cfg.home, "banks")])
    except KeyError:
        _mark(conn, statement_id, "parse_failed", f"no bank profile for {st['bank_id']}")
        return {**result, "status": "parse_failed", "detail": f"no bank profile for {st['bank_id']}"}
    try:
        pages = _read(st["file_path"], cfg, profile, extractor, secret_resolver)
        if not profile.detects("\n".join(p.text or "" for p in pages)):
            raise ParseError("parse_failed", f"this does not look like a {profile.name} statement")
        parsed = parse_pages(pages, profile)
    except ParseError as e:
        _mark(conn, statement_id, e.kind, str(e))
        return {**result, "status": e.kind, "detail": str(e)}

    with ledger.transaction(conn):
        rows = []
        for r in parsed.rows:
            cp = _counterparty_id(conn, r["counterparty"], r["counterparty_kind"]) if r["counterparty"] else None
            rows.append({**r, "counterparty_id": cp})
        counts = ledger.ingest_rows(conn, st["account_id"], rows, actor=actor, statement_id=statement_id)
        conn.execute(
            "UPDATE statements SET status='parsed', status_detail=?, period_from=?, period_to=?, "
            "opening_minor=?, closing_minor=?, parsed_at=? WHERE statement_id=?",
            ("; ".join(parsed.warnings) or None, parsed.period_from, parsed.period_to,
             parsed.opening_minor, parsed.closing_minor, ledger._now(conn), statement_id))
    return {**result, **counts, "status": "parsed", "rows": len(parsed.rows),
            "period_from": parsed.period_from, "period_to": parsed.period_to}


def parse_pending(conn, cfg, actor, retry=False, **kw):
    statuses = ("received", "parse_failed", "unbalanced") if retry else ("received",)
    ids = [r[0] for r in conn.execute(
        f"SELECT statement_id FROM statements WHERE status IN ({','.join('?' * len(statuses))}) "
        "ORDER BY received_at, statement_id", statuses)]
    return [parse_statement(conn, cfg, sid, actor, **kw) for sid in ids]
