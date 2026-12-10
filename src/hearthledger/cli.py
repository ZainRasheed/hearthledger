"""hearthledger command line (LLD §7).

With --json, stdout is a single JSON object. Exit codes: 0 ok, 1 error, 2 needs attention.
Every write records an actor: --actor, else $HEARTHLEDGER_ACTOR, else 'cli'.
"""

import argparse
import datetime
import json
import os
import secrets
import sqlite3
import sys
import tomllib

from . import config, db, ledger, linker, mail, money, statements, summarizer
from .dates import to_iso
from .money import format_inr

EXIT_OK, EXIT_ERROR, EXIT_ATTENTION = 0, 1, 2
MONEY_KEYS = {"by_user", "by_tag", "income_by_user"}


def _parser():
    p = argparse.ArgumentParser(prog="hearthledger", description=__doc__.splitlines()[0])
    p.add_argument("--json", action="store_true", help="print one JSON object")
    p.add_argument("--actor", default=os.environ.get("HEARTHLEDGER_ACTOR", "cli"))
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create ~/.hearthledger and the database")
    sub.add_parser("migrate", help="apply pending database migrations")

    bank = sub.add_parser("bank").add_subparsers(dest="action", required=True)
    bank.add_parser("list")

    user = sub.add_parser("user").add_subparsers(dest="action", required=True)
    u = user.add_parser("add"); u.add_argument("name")
    user.add_parser("list")

    acc = sub.add_parser("account").add_subparsers(dest="action", required=True)
    a = acc.add_parser("add", help="only the last 4 digits are kept")
    a.add_argument("--user", required=True); a.add_argument("--bank", required=True)
    a.add_argument("--last4", required=True); a.add_argument("--label")
    a.add_argument("--kind", default="savings", choices=["savings", "current", "credit_card"])
    a = acc.add_parser("list"); a.add_argument("--user")

    grp = sub.add_parser("group").add_subparsers(dest="action", required=True)
    g = grp.add_parser("create"); g.add_argument("name"); g.add_argument("--owner", required=True)
    g = grp.add_parser("join"); g.add_argument("group"); g.add_argument("--user", required=True)
    for name in ("share", "unshare"):
        g = grp.add_parser(name); g.add_argument("group")
        g.add_argument("--account", required=True); g.add_argument("--user", required=True)
    g = grp.add_parser("leave"); g.add_argument("group"); g.add_argument("--user", required=True)
    grp.add_parser("list")

    src = sub.add_parser("source").add_subparsers(dest="action", required=True)
    s = src.add_parser("add"); s.add_argument("--account", required=True)
    s.add_argument("--method", required=True, choices=["email_subscription", "sms_request", "manual_request"])
    s.add_argument("--sender"); s.add_argument("--subject-re"); s.add_argument("--cadence")
    src.add_parser("list")

    stm = sub.add_parser("statement", help="statement files").add_subparsers(dest="action", required=True)
    s = stm.add_parser("add", help="copy a statement file into the private store")
    s.add_argument("file"); s.add_argument("--account", required=True)
    s.add_argument("--source"); s.add_argument("--msgid")
    s = stm.add_parser("list"); s.add_argument("--status")
    s = stm.add_parser("layout", help="table structure with names and numbers masked")
    s.add_argument("statement")

    pa = sub.add_parser("parse", help="parse received statements into the ledger")
    pa.add_argument("--statement"); pa.add_argument("--retry", action="store_true",
                                                    help="also retry parse_failed and unbalanced statements")

    fe = sub.add_parser("fetch", help="download new statement emails (mailbox opened read-only)")
    fe.add_argument("--account"); fe.add_argument("--since", help="YYYY-MM-DD; default: since last seen")
    fe.add_argument("--recheck", action="store_true", help="look at emails already handled again")

    mb = sub.add_parser("mailbox", help="mailbox setup").add_subparsers(dest="action", required=True)
    m = mb.add_parser("check", help="log in and count matching statement emails; downloads nothing")
    m.add_argument("--account"); m.add_argument("--since")

    cf = sub.add_parser("config", help="local settings (~/.hearthledger/config.local.toml)")
    cfs = cf.add_subparsers(dest="action", required=True)
    c = cfs.add_parser("set"); c.add_argument("key"); c.add_argument("value")
    cfs.add_parser("show")

    i = sub.add_parser("ingest", help="ingest parsed rows from a JSON file")
    i.add_argument("file"); i.add_argument("--account", required=True); i.add_argument("--statement")

    l = sub.add_parser("link", help="link transfers between ledger accounts")
    l.add_argument("--today"); l.add_argument("--days", type=int)

    pe = sub.add_parser("pending", help="rows waiting for tags, with counterparty history")
    pe.add_argument("--limit", type=int)
    tg = sub.add_parser("tag").add_subparsers(dest="action", required=True)
    tg.add_parser("auto", help="tag rows that bank rails or counterparty history settle (no model)")
    ask = sub.add_parser("ask", help="batched questions to users").add_subparsers(dest="action", required=True)
    q = ask.add_parser("compose", help="gather one numbered message for a user, about accounts shared in a group")
    q.add_argument("--user", required=True); q.add_argument("--group", required=True)
    q.add_argument("--max", type=int, default=10)
    q = ask.add_parser("answer", help="record a user's answer to one item")
    q.add_argument("--batch", required=True); q.add_argument("--item", type=int, required=True)
    q.add_argument("--by", required=True, help="user_id of the person answering (must be the one asked)")
    q.add_argument("--tags", help="comma-separated category tags"); q.add_argument("--summary")
    q.add_argument("--keep", action="store_true", help="the guess was right")
    yn = q.add_mutually_exclusive_group(); yn.add_argument("--yes", action="store_true")
    yn.add_argument("--no", action="store_true")
    q.add_argument("--amount", help="on-behalf: the rupee amount it covered"); q.add_argument("--text")
    q = ask.add_parser("list"); q.add_argument("--open", action="store_true")
    q = ask.add_parser("show"); q.add_argument("batch")
    q = ask.add_parser("cancel", help="withdraw a batch nobody answered"); q.add_argument("batch")
    q = ask.add_parser("expire", help="withdraw questions unanswered after N days")
    q.add_argument("--days", type=int, default=7)
    rp = sub.add_parser("report", help="numbers for a month's summary")
    rp.add_argument("--month", required=True)
    who = rp.add_mutually_exclusive_group(); who.add_argument("--group"); who.add_argument("--user")
    ap = sub.add_parser("apply", help="apply a tag/summary batch from a JSON file"); ap.add_argument("file")

    sp = sub.add_parser("spend", help="effective spend and income")
    who = sp.add_mutually_exclusive_group(); who.add_argument("--group"); who.add_argument("--user")
    sp.add_argument("--from", dest="date_from"); sp.add_argument("--to", dest="date_to")
    return p


def _init(cfg):
    os.makedirs(cfg.home, mode=0o700, exist_ok=True)
    os.chmod(cfg.home, 0o700)
    os.makedirs(cfg.statements_dir, mode=0o700, exist_ok=True)
    salt = os.path.join(cfg.home, "salt")
    if not os.path.exists(salt):
        fd = os.open(salt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    if not os.path.exists(cfg.db_path):
        os.close(os.open(cfg.db_path, os.O_WRONLY | os.O_CREAT, 0o600))
    os.chmod(cfg.db_path, 0o600)
    conn = db.connect(cfg.db_path)
    applied = db.migrate(conn)
    conn.close()
    return {"home": cfg.home, "database": cfg.db_path, "migrations_applied": applied}


def _date_arg(value):
    return datetime.date.fromisoformat(to_iso(value)) if value else None


def _run(args, cfg):
    if args.cmd == "init":
        return _init(cfg)
    if args.cmd == "config":
        if args.action == "set":
            return config.set_value(cfg.home, args.key, args.value)
        return config.load(cfg.home).data
    if not os.path.exists(cfg.db_path):
        raise ledger.LedgerError(f"no database at {cfg.db_path}; run `hearthledger init` first")
    conn = db.connect(cfg.db_path)
    try:
        if args.cmd != "migrate":
            db.migrate(conn)          # migrations only add; an older database catches up first
        return _dispatch(args, cfg, conn)
    finally:
        conn.close()


def _dispatch(args, cfg, conn):
    act = args.actor
    c, a = args.cmd, getattr(args, "action", None)
    if c == "migrate":
        return {"migrations_applied": db.migrate(conn)}
    if c == "bank":
        return {"banks": [dict(r) for r in conn.execute("SELECT * FROM banks ORDER BY bank_id")]}
    if c == "user" and a == "add":
        return {"user_id": ledger.add_user(conn, args.name, actor=act)}
    if c == "user" and a == "list":
        return {"users": [dict(r) for r in conn.execute("SELECT user_id, display_name FROM users ORDER BY display_name")]}
    if c == "account" and a == "add":
        return {"account_id": ledger.add_account(conn, args.user, args.bank, args.last4, actor=act,
                                                 label=args.label, kind=args.kind)}
    if c == "account" and a == "list":
        return {"accounts": ledger.list_accounts(conn, args.user)}
    if c == "group":
        if a == "create":
            return {"group_id": ledger.create_group(conn, args.name, args.owner, actor=act)}
        if a == "join":
            ledger.join_group(conn, args.group, args.user, actor=act)
        elif a == "share":
            ledger.share_account(conn, args.group, args.account, args.user, actor=act)
        elif a == "unshare":
            ledger.unshare_account(conn, args.group, args.account, args.user, actor=act)
        elif a == "leave":
            ledger.leave_group(conn, args.group, args.user, actor=act)
        elif a == "list":
            return {"groups": ledger.list_groups(conn)}
        return {"ok": True}
    if c == "source" and a == "add":
        return {"source_id": ledger.add_source(conn, args.account, args.method, actor=act, sender=args.sender,
                                               subject_re=args.subject_re, cadence=args.cadence)}
    if c == "source" and a == "list":
        return {"sources": ledger.list_sources(conn)}
    if c == "fetch":
        return mail.fetch(conn, cfg, actor=act, account_id=args.account, since=_date_arg(args.since),
                          recheck=args.recheck)
    if c == "mailbox" and a == "check":
        out = mail.fetch(conn, cfg, actor=act, account_id=args.account, since=_date_arg(args.since),
                         dry_run=True)
        return {"login": "ok" if out["sources"] else "not tried (no email sources)", **out}
    if c == "statement" and a == "add":
        return statements.add_statement(conn, cfg, args.account, args.file, actor=act,
                                        source_id=args.source, email_msgid=args.msgid)
    if c == "statement" and a == "list":
        return {"statements": statements.list_statements(conn, status=args.status)}
    if c == "statement" and a == "layout":
        out = statements.statement_layout(conn, cfg, args.statement)
        if "error" in out:
            raise ledger.LedgerError(out["error"])
        return out
    if c == "parse":
        if args.statement:
            results = [statements.parse_statement(conn, cfg, args.statement, actor=act)]
        else:
            results = statements.parse_pending(conn, cfg, actor=act, retry=args.retry)
        failed = sum(1 for r in results if r["status"] != "parsed")
        return {"results": results, "parsed": len(results) - failed, "failed": failed,
                "inserted": sum(r["inserted"] for r in results)}
    if c == "ingest":
        with open(args.file) as f:
            data = json.load(f)
        rows = data["rows"] if isinstance(data, dict) else data
        return ledger.ingest_rows(conn, args.account, rows, actor=act, statement_id=args.statement)
    if c == "link":
        lk = cfg.data["linker"]
        return linker.link(conn, today=args.today, window_days=args.days or lk["window_days"],
                           max_day_gap=lk["max_day_gap"], confirm_at=lk["confirm_at"],
                           propose_at=lk["propose_at"], actor=act)
    if c == "pending":
        return {"rows": summarizer.pending_with_hints(conn, limit=args.limit or cfg.data["summarizer"]["batch_size"])}
    if c == "tag" and a == "auto":
        return summarizer.auto_tag(conn, actor=act)
    if c == "ask" and a == "compose":
        q = summarizer.compose(conn, args.user, args.group, actor=act, max_items=args.max,
                               ask_below=cfg.data["summarizer"]["ask_below_confidence"])
        return q or {"batch_id": None}
    if c == "ask" and a == "answer":
        share = money.parse_amount(args.amount) if args.amount else None
        if args.amount and (share is None or share <= 0):
            raise ValueError("--amount must be a positive rupee amount")
        tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else None
        return summarizer.answer(conn, args.batch, args.item, by=args.by, actor=act, tags=tags, summary=args.summary,
                                 keep=args.keep, yes=True if args.yes else False if args.no else None,
                                 share_minor=share, text=args.text)
    if c == "ask" and a == "list":
        return {"batches": summarizer.list_batches(conn, open_only=args.open)}
    if c == "ask" and a == "expire":
        return summarizer.expire(conn, args.days, actor=act)
    if c == "ask" and a == "cancel":
        return summarizer.cancel(conn, args.batch, actor=act)
    if c == "ask" and a == "show":
        return summarizer.show_batch(conn, args.batch)
    if c == "report":
        return summarizer.report(conn, args.month, user_id=args.user, group_id=args.group)
    if c == "apply":
        items = ledger.load_batch(args.file)
        ledger.apply_batch(conn, items, actor=act)
        return {"applied": len(items)}
    if c == "spend":
        return linker.spend(conn, group_id=args.group, user_id=args.user,
                            date_from=args.date_from, date_to=args.date_to)
    raise ledger.LedgerError(f"unhandled command {c} {a or ''}".strip())


def _print_human(result):
    for k, v in result.items():
        if isinstance(v, list):
            print(f"{k}:")
            for item in v:
                if isinstance(item, dict):
                    print("  " + "  ".join(f"{ik}={iv}" for ik, iv in item.items()))
                else:
                    print(f"  {item}")
        elif isinstance(v, dict):
            print(f"{k}:")
            for ik, iv in v.items():
                print(f"  {ik}: {format_inr(iv) if k in MONEY_KEYS else iv}")
        else:
            print(f"{k}: {v}")


def _needs_attention(args, result):
    """LLD §7: exit 2 tells a gate script to wake its agent."""
    if args.cmd == "link":
        return result.get("proposed", 0) > 0
    if args.cmd == "pending":
        return bool(result.get("rows"))
    if args.cmd == "parse":
        return result.get("failed", 0) > 0
    if args.cmd == "fetch":
        return bool(result.get("problems"))
    if args.cmd == "tag":
        return result.get("left", 0) > 0
    return False


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        try:
            cfg = config.load()
        except tomllib.TOMLDecodeError as e:
            raise ledger.LedgerError(f"config.local.toml is not valid TOML: {e}") from e
        result = _run(args, cfg)
        code = EXIT_ATTENTION if _needs_attention(args, result) else EXIT_OK
    except sqlite3.IntegrityError as e:
        result, code = {"error": f"rejected by the database (unknown id or duplicate?): {e}"}, EXIT_ERROR
    except (ledger.LedgerError, ValueError, KeyError, TypeError, OSError, json.JSONDecodeError,
            sqlite3.Error) as e:
        result, code = {"error": f"{type(e).__name__}: {e}"}, EXIT_ERROR
    except Exception as e:                  # its text may quote untrusted input (an email, a PDF)
        if os.environ.get("HEARTHLEDGER_DEBUG"):
            raise
        result, code = {"error": f"unexpected {type(e).__name__} (details hidden; rerun with "
                                 "HEARTHLEDGER_DEBUG=1 to see them)"}, EXIT_ERROR
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif code == EXIT_ERROR:
        print(f"error: {result['error']}", file=sys.stderr)
    else:
        _print_human(result)
    return code
