"""Ledger operations. Every write goes through here and records who made it (`actor`)."""

from contextlib import contextmanager
import json
import secrets as _rand

from . import dedupe
from .dates import to_iso
from .money import parse_amount
from .privacy import mask_account

SUMMARY_MAX_WORDS = 8
TAG_SOURCES = {"rule", "history", "model", "user"}


class LedgerError(Exception):
    """A request that breaks a ledger rule (ownership, membership, vocabulary...)."""


def _id(prefix, nbytes=4):
    return f"{prefix}_{_rand.token_hex(nbytes)}"


def _now(conn):
    return conn.execute("SELECT strftime('%Y-%m-%dT%H:%M:%SZ','now')").fetchone()[0]


@contextmanager
def transaction(conn):
    """BEGIN/COMMIT, or a SAVEPOINT when already inside a transaction (so callers can nest)."""
    # SQLite may already have rolled everything back (OR ROLLBACK, disk full, I/O error); then there
    # is nothing to undo, and trying would hide the original error.
    if conn.in_transaction:
        conn.execute("SAVEPOINT nested")
        try:
            yield conn
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK TO nested")
                conn.execute("RELEASE nested")
            raise
        conn.execute("RELEASE nested")
        return
    conn.execute("BEGIN")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


# ---------------------------------------------------------------- users, banks, accounts

def add_user(conn, display_name, actor, whatsapp_ref=None):
    uid = _id("u", 3)
    conn.execute("INSERT INTO users (user_id, display_name, whatsapp_ref) VALUES (?,?,?)",
                 (uid, display_name.strip(), whatsapp_ref))
    return uid


def add_bank(conn, bank_id, name):
    conn.execute("INSERT INTO banks (bank_id, name) VALUES (?,?) ON CONFLICT(bank_id) DO NOTHING",
                 (bank_id, name))


def add_account(conn, user_id, bank_id, number_or_last4, actor, label=None, kind="savings"):
    """Store an account by its last 4 digits only. The full number is never kept."""
    acc = _id("acc")
    conn.execute("INSERT INTO bank_accounts (account_id, user_id, bank_id, last4, label, kind) "
                 "VALUES (?,?,?,?,?,?)",
                 (acc, user_id, bank_id, mask_account(number_or_last4), label, kind))
    return acc


def account_owner(conn, account_id):
    r = conn.execute("SELECT user_id FROM bank_accounts WHERE account_id=?", (account_id,)).fetchone()
    if not r:
        raise LedgerError(f"unknown account {account_id}")
    return r["user_id"]


def list_accounts(conn, user_id=None):
    return [dict(r) for r in conn.execute(
        "SELECT a.account_id, a.user_id, u.display_name, a.bank_id, a.last4, a.label, a.kind "
        "FROM bank_accounts a JOIN users u USING (user_id) "
        "WHERE (:u IS NULL OR a.user_id = :u) ORDER BY u.display_name, a.bank_id", {"u": user_id})]


# ---------------------------------------------------------------- groups and sharing

def create_group(conn, name, created_by, actor):
    gid = _id("g", 3)
    with transaction(conn):
        conn.execute("INSERT INTO groups (group_id, name, created_by) VALUES (?,?,?)",
                     (gid, name.strip(), created_by))
        conn.execute("INSERT INTO group_members (group_id, user_id, role) VALUES (?,?,'owner')",
                     (gid, created_by))
    return gid


def join_group(conn, group_id, user_id, actor):
    conn.execute("INSERT INTO group_members (group_id, user_id) VALUES (?,?) "
                 "ON CONFLICT DO NOTHING", (group_id, user_id))


def _is_member(conn, group_id, user_id):
    return conn.execute("SELECT 1 FROM group_members WHERE group_id=? AND user_id=?",
                        (group_id, user_id)).fetchone() is not None


def share_account(conn, group_id, account_id, user_id, actor):
    """U3: a member shares one of their own accounts into a group."""
    if not _is_member(conn, group_id, user_id):
        raise LedgerError("only group members can share accounts")
    if account_owner(conn, account_id) != user_id:
        raise LedgerError("users can only share their own accounts")
    conn.execute("INSERT INTO group_accounts (group_id, account_id, shared_by) VALUES (?,?,?) "
                 "ON CONFLICT DO NOTHING", (group_id, account_id, user_id))


def unshare_account(conn, group_id, account_id, user_id, actor):
    if account_owner(conn, account_id) != user_id:
        raise LedgerError("users can only unshare their own accounts")
    conn.execute("DELETE FROM group_accounts WHERE group_id=? AND account_id=?", (group_id, account_id))


def leave_group(conn, group_id, user_id, actor):
    """U6: leaving removes the member and every account they shared into the group."""
    with transaction(conn):
        conn.execute("DELETE FROM group_accounts WHERE group_id=? AND shared_by=?", (group_id, user_id))
        conn.execute("DELETE FROM group_members WHERE group_id=? AND user_id=?", (group_id, user_id))


def group_account_ids(conn, group_id):
    return [r[0] for r in conn.execute(
        "SELECT account_id FROM group_accounts WHERE group_id=? ORDER BY shared_at, account_id",
        (group_id,))]


def list_groups(conn):
    return [dict(r) for r in conn.execute(
        "SELECT g.group_id, g.name, count(DISTINCT m.user_id) AS members, "
        "count(DISTINCT a.account_id) AS shared_accounts FROM groups g "
        "LEFT JOIN group_members m USING (group_id) LEFT JOIN group_accounts a USING (group_id) "
        "GROUP BY g.group_id ORDER BY g.name")]


# ---------------------------------------------------------------- statement sources

def add_source(conn, account_id, method, actor, sender=None, subject_re=None, cadence=None):
    sid = _id("src")
    conn.execute("INSERT INTO statement_sources (source_id, account_id, method, sender, subject_re, cadence) "
                 "VALUES (?,?,?,?,?,?)", (sid, account_id, method, sender, subject_re, cadence))
    return sid


def list_sources(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM statement_sources ORDER BY account_id")]


# ---------------------------------------------------------------- ingest

def _normalise_row(r):
    if not isinstance(r, dict) or not r.get("tx_date"):
        raise ValueError(f"row needs a tx_date: {r!r}"[:120])
    amount = r["amount_minor"] if "amount_minor" in r else parse_amount(r.get("amount"))
    if amount is None:
        raise ValueError(f"row has no amount: {r.get('narration')!r}")
    balance = r["balance_minor"] if "balance_minor" in r else parse_amount(r.get("balance"))
    return {
        "tx_date": to_iso(r["tx_date"]),
        "value_date": to_iso(r["value_date"]) if r.get("value_date") else None,
        "amount_minor": amount,
        "balance_minor": balance,
        "narration": (r.get("narration") or "").strip(),
        "reference": (r.get("reference") or None),
        "channel": r.get("channel"),
        "counterparty_id": r.get("counterparty_id"),
    }


def ingest_rows(conn, account_id, rows, actor, statement_id=None):
    """Insert parsed rows; duplicates (same dedupe_key) are skipped. All-or-nothing."""
    norm = [_normalise_row(r) for r in rows]          # validate everything before writing
    dedupe.assign_ordinals([n for n in norm if n["balance_minor"] is None])
    inserted = 0
    with transaction(conn):
        for n in norm:
            key = dedupe.make_key(account_id, n["tx_date"], n["amount_minor"], n["balance_minor"],
                                  n["narration"], n["reference"], n.get("ordinal"))
            cur = conn.execute(
                "INSERT INTO transactions (account_id, statement_id, tx_date, value_date, amount_minor, "
                "balance_minor, channel, reference, narration_raw, counterparty_id, dedupe_key, updated_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING",
                (account_id, statement_id, n["tx_date"], n["value_date"], n["amount_minor"],
                 n["balance_minor"], n["channel"], n["reference"], n["narration"], n["counterparty_id"],
                 key, actor))
            inserted += cur.rowcount
    return {"inserted": inserted, "skipped": len(norm) - inserted}


# ---------------------------------------------------------------- tagging

def pending(conn, limit=25):
    """Rows the Summarizer still has to tag, oldest first."""
    return [dict(r) for r in conn.execute(
        "SELECT t.tx_id, t.account_id, t.tx_date, t.amount_minor, t.channel, t.reference, "
        "t.narration_raw FROM transactions t WHERE t.state='new' "
        "AND NOT EXISTS (SELECT 1 FROM transaction_tags x "
        "               WHERE x.tx_id=t.tx_id AND x.tag LIKE 'transfer:%') "
        "ORDER BY t.tx_date, t.tx_id LIMIT ?", (limit,))]


def _category_tags(conn):
    return {r[0] for r in conn.execute("SELECT tag FROM tags WHERE kind='category'")}


def apply_batch(conn, items, actor):
    """Apply tags/summaries from the Summarizer or a user. Validates all items, then writes atomically.

    item = {tx_id, tags: [..], summary, description?, source: model|rule|history|user,
            confidence?, reason?}
    """
    categories = _category_tags(conn)
    if len({it.get("tx_id") for it in items}) != len(items):
        raise LedgerError("a batch may mention each tx_id only once")
    for it in items:
        if not isinstance(it, dict) or "tx_id" not in it:
            raise LedgerError("every item needs a tx_id")
        if len(set(it.get("tags", []))) != len(it.get("tags", [])):
            raise LedgerError(f"tx {it['tx_id']}: duplicate tags")
        src = it.get("source")
        if src not in TAG_SOURCES:
            raise LedgerError(f"tx {it.get('tx_id')}: source must be one of {sorted(TAG_SOURCES)}")
        bad = [t for t in it.get("tags", []) if t not in categories]
        if bad:
            raise LedgerError(f"tx {it['tx_id']}: unknown or system tag(s) {bad}")
        summary = it.get("summary")
        if summary is not None and len(summary.split()) > SUMMARY_MAX_WORDS:
            raise LedgerError(f"tx {it['tx_id']}: summary longer than {SUMMARY_MAX_WORDS} words")
        tx = conn.execute("SELECT state FROM transactions WHERE tx_id=?", (it["tx_id"],)).fetchone()
        if not tx:
            raise LedgerError(f"unknown tx {it['tx_id']}")
        if tx["state"] == "confirmed" and src != "user":
            raise LedgerError(f"tx {it['tx_id']} was confirmed by a user; only a user can change it")
    now = _now(conn)
    with transaction(conn):
        for it in items:
            src = it["source"]
            conf = 1.0 if src == "user" else float(it.get("confidence", 0.5))
            state = "confirmed" if src == "user" else "assumed"
            if it.get("tags"):
                conn.execute("DELETE FROM transaction_tags WHERE tx_id=? AND tag IN "
                             "(SELECT tag FROM tags WHERE kind='category')", (it["tx_id"],))
                for tag in it["tags"]:
                    conn.execute("INSERT INTO transaction_tags (tx_id, tag, source, confidence, actor) "
                                 "VALUES (?,?,?,?,?)", (it["tx_id"], tag, src, conf, actor))
                    if src != "user":
                        conn.execute("INSERT INTO assumptions (tx_id, field, value, reason, confidence, actor) "
                                     "VALUES (?,?,?,?,?,?)",
                                     (it["tx_id"], "tag", tag, it.get("reason") or "", conf, actor))
            conn.execute("UPDATE transactions SET summary=coalesce(?, summary), "
                         "description=coalesce(?, description), state=?, updated_by=?, updated_at=? "
                         "WHERE tx_id=?",
                         (it.get("summary"), it.get("description"), state, actor, now, it["tx_id"]))


def load_batch(path):
    with open(path) as f:
        data = json.load(f)
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise LedgerError("batch file must be a list or {\"items\": [...]}")
    return items
