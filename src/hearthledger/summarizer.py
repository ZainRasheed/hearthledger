"""Summarizer support (LLD §8): tags from rules and history, hints for the model, batched questions,
answers, and the period report. Deterministic: the model decides tags; this module stores and checks.
Nothing here sends messages; question text is returned for the agent to deliver."""

import datetime
import json
import re
import secrets
from collections import Counter

from . import ledger, linker
from .ledger import LedgerError, transaction
from .money import format_inr

# channel -> (tag, summary, sign the row must have: -1 debit, 1 credit)
RULES = {"interest": ("income", "Interest credit", 1),
         "charge": ("fees", "Bank charge", -1),
         "atm": ("cash", "ATM withdrawal", -1)}
RULE_CONFIDENCE = 0.95
HISTORY_FROM_USER = 0.9          # a user once confirmed this counterparty's tag
HISTORY_CONSISTENT = 0.75        # at least 3 earlier guesses, all the same
CONSISTENT_MIN_ROWS = 3
ON_BEHALF_DAYS = 30
_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")

_NOT_TRANSFER = ("NOT EXISTS (SELECT 1 FROM transaction_tags x WHERE x.tx_id=t.tx_id "
                 "AND x.tag LIKE 'transfer:%')")


def _cats(conn, tx_id):
    return sorted(r[0] for r in conn.execute(
        "SELECT x.tag FROM transaction_tags x JOIN tags g USING (tag) WHERE x.tx_id=? AND g.kind='category'",
        (tx_id,)))


def _amount(paise):
    sign = "-" if paise < 0 else ""
    rupees, p = divmod(abs(paise), 100)
    return f"{sign}{rupees}.{p:02d}"


def _date(iso):
    return datetime.date.fromisoformat(iso).strftime("%d %b %Y")


# ------------------------------------------------------------------ rules and history

def _history_guess(conn, tx):
    """(tags, summary, confidence, reason) from earlier rows of the same counterparty and direction."""
    if not tx["counterparty_id"]:
        return None
    same = ("t.counterparty_id=? AND t.tx_id != ? AND (t.amount_minor < 0) = (? < 0) AND " + _NOT_TRANSFER)
    args = (tx["counterparty_id"], tx["tx_id"], tx["amount_minor"])
    confirmed = conn.execute(
        f"SELECT t.tx_id, t.summary FROM transactions t WHERE {same} AND t.state='confirmed' "
        "AND EXISTS (SELECT 1 FROM transaction_tags x JOIN tags g USING (tag) "
        "            WHERE x.tx_id=t.tx_id AND g.kind='category' AND x.source='user') "
        "ORDER BY t.tx_date DESC, t.tx_id DESC LIMIT 1", args).fetchone()
    if confirmed:
        return (_cats(conn, confirmed["tx_id"]), confirmed["summary"], HISTORY_FROM_USER,
                "same counterparty, tag confirmed by a user before")
    rows = conn.execute(
        f"SELECT t.tx_id, t.summary FROM transactions t WHERE {same} AND t.state IN ('assumed','confirmed') "
        "ORDER BY t.tx_date DESC, t.tx_id DESC", args).fetchall()
    sets = []
    for r in rows:
        tags = conn.execute("SELECT x.tag, x.confidence FROM transaction_tags x JOIN tags g USING (tag) "
                            "WHERE x.tx_id=? AND g.kind='category' ORDER BY x.tag", (r["tx_id"],)).fetchall()
        if not tags or min(t["confidence"] for t in tags) < 0.6:
            return None
        sets.append(tuple(t["tag"] for t in tags))
    if len(sets) >= CONSISTENT_MIN_ROWS and len(set(sets)) == 1:
        return (list(sets[0]), rows[0]["summary"], HISTORY_CONSISTENT,
                f"same counterparty, {len(sets)} earlier rows all tagged the same")
    return None


def auto_tag(conn, actor, limit=None):
    """Tag 'new' rows that rules or history settle, without the model. Returns counts."""
    rows = conn.execute(
        f"SELECT t.tx_id, t.amount_minor, t.channel, t.counterparty_id FROM transactions t "
        f"WHERE t.state='new' AND {_NOT_TRANSFER} ORDER BY t.tx_date, t.tx_id"
        + (" LIMIT ?" if limit else ""), ((limit,) if limit else ())).fetchall()
    items, counts = [], Counter()
    for tx in rows:
        rule = RULES.get(tx["channel"] or "")
        if rule and (tx["amount_minor"] > 0) == (rule[2] > 0):
            items.append({"tx_id": tx["tx_id"], "tags": [rule[0]], "summary": rule[1], "source": "rule",
                          "confidence": RULE_CONFIDENCE, "reason": f"bank rail: {tx['channel']}"})
            counts["rule"] += 1
            continue
        guess = _history_guess(conn, tx)
        if guess:
            tags, summary, conf, reason = guess
            items.append({"tx_id": tx["tx_id"], "tags": tags, "summary": summary, "source": "history",
                          "confidence": conf, "reason": reason})
            counts["history"] += 1
    if items:
        ledger.apply_batch(conn, items, actor=actor)
    left = conn.execute(f"SELECT count(*) FROM transactions t WHERE t.state='new' AND {_NOT_TRANSFER}").fetchone()[0]
    return {"rule": counts["rule"], "history": counts["history"], "left": left}


def pending_with_hints(conn, limit=25):
    """`pending` rows plus what the ledger already knows about each counterparty."""
    out = []
    for p in ledger.pending(conn, limit=limit):
        cp_id = conn.execute("SELECT counterparty_id FROM transactions WHERE tx_id=?", (p["tx_id"],)).fetchone()[0]
        p["amount"] = _amount(p["amount_minor"])
        p["counterparty"], p["history"] = None, {"tags": {}, "last_summary": None}
        if cp_id:
            cp = conn.execute("SELECT name, kind FROM counterparties WHERE counterparty_id=?", (cp_id,)).fetchone()
            p["counterparty"] = {"name": cp["name"], "kind": cp["kind"]}
            tags = conn.execute(
                "SELECT x.tag, count(*) n FROM transactions t JOIN transaction_tags x USING (tx_id) "
                "JOIN tags g ON g.tag=x.tag WHERE t.counterparty_id=? AND t.tx_id != ? AND g.kind='category' "
                "GROUP BY x.tag ORDER BY n DESC, x.tag", (cp_id, p["tx_id"])).fetchall()
            p["history"]["tags"] = {r["tag"]: r["n"] for r in tags}
            last = conn.execute("SELECT summary FROM transactions WHERE counterparty_id=? AND tx_id != ? "
                                "AND summary IS NOT NULL ORDER BY tx_date DESC, tx_id DESC LIMIT 1",
                                (cp_id, p["tx_id"])).fetchone()
            p["history"]["last_summary"] = last[0] if last else None
        out.append(p)
    return out


# ------------------------------------------------------------------ questions

def _acct(conn, account_id):
    a = conn.execute("SELECT label, last4 FROM bank_accounts WHERE account_id=?", (account_id,)).fetchone()
    return f"{a['label'] or 'account'} ••{a['last4']}"


def _tx(conn, tx_id):
    return conn.execute(
        "SELECT t.*, c.name AS cp_name, c.kind AS cp_kind FROM transactions t "
        "LEFT JOIN counterparties c USING (counterparty_id) WHERE t.tx_id=?", (tx_id,)).fetchone()


def _first_name(conn, user_id):
    return conn.execute("SELECT display_name FROM users WHERE user_id=?", (user_id,)).fetchone()[0].split()[0]


def _link_items(conn, accounts):
    marks = ",".join("?" * len(accounts))
    rows = conn.execute(
        f"SELECT l.link_id, l.out_tx_id, l.in_tx_id FROM transfer_links l "
        f"JOIN transactions o ON o.tx_id=l.out_tx_id LEFT JOIN transactions i ON i.tx_id=l.in_tx_id "
        f"WHERE l.status='proposed' AND l.kind != 'on_behalf' "
        f"AND (o.account_id IN ({marks}) OR i.account_id IN ({marks})) "
        f"AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.link_id=l.link_id AND q.kind='link' AND q.answered_at IS NULL) "
        f"ORDER BY o.tx_date, l.link_id", accounts + accounts).fetchall()
    for r in rows:
        o = _tx(conn, r["out_tx_id"])
        i = _tx(conn, r["in_tx_id"]) if r["in_tx_id"] else None
        line = (f"Same money moving? {_date(o['tx_date'])} {format_inr(-o['amount_minor'])} from "
                f"{_acct(conn, o['account_id'])}" + (f" to {_acct(conn, i['account_id'])} on {_date(i['tx_date'])}"
                                                     if i else "") + " (yes/no)")
        yield {"kind": "link", "tx_id": o["tx_id"], "link_id": r["link_id"], "line": line}


def _on_behalf_items(conn, user_id, accounts):
    marks = ",".join("?" * len(accounts))
    links = conn.execute(
        f"SELECT l.link_id, l.out_tx_id, l.in_tx_id FROM transfer_links l JOIN transactions i ON i.tx_id=l.in_tx_id "
        f"WHERE l.kind='user_to_user' AND l.status='confirmed' AND i.account_id IN ({marks}) "
        f"AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.link_id=l.link_id AND q.kind='on_behalf') "
        f"ORDER BY i.tx_date", accounts).fetchall()
    for l in links:
        i, o = _tx(conn, l["in_tx_id"]), _tx(conn, l["out_tx_id"])
        drawn = conn.execute("SELECT coalesce(sum(share_minor),0) FROM transfer_links WHERE kind='on_behalf' "
                             "AND status='confirmed' AND out_tx_id=? AND in_tx_id=?",
                             (l["out_tx_id"], l["in_tx_id"])).fetchone()[0]
        if drawn >= i["amount_minor"]:
            continue
        earliest = (datetime.date.fromisoformat(i["tx_date"]) - datetime.timedelta(days=ON_BEHALF_DAYS)).isoformat()
        cands = conn.execute(
            f"SELECT t.tx_id, t.tx_date, t.amount_minor FROM transactions t LEFT JOIN counterparties c USING (counterparty_id) "
            f"WHERE t.account_id IN ({marks}) AND t.amount_minor < 0 AND -t.amount_minor >= ? "
            f"AND t.tx_date BETWEEN ? AND ? AND coalesce(c.kind,'unknown') IN ('merchant','unknown') "
            f"AND {_NOT_TRANSFER}", accounts + [i["amount_minor"], earliest, i["tx_date"]]).fetchall()
        if not cands:
            continue
        p = min(cands, key=lambda c: (-c["amount_minor"] - i["amount_minor"],
                                      (datetime.date.fromisoformat(i["tx_date"]) -
                                       datetime.date.fromisoformat(c["tx_date"])).days, c["tx_id"]))
        pt = _tx(conn, p["tx_id"])
        payer = _first_name(conn, ledger.account_owner(conn, o["account_id"]))
        share = min(i["amount_minor"] - drawn, -pt["amount_minor"])
        line = (f"Was {payer}'s {format_inr(i['amount_minor'])} on {_date(i['tx_date'])} for "
                f"{pt['cp_name'] or pt['summary'] or 'a payment'} ({format_inr(-pt['amount_minor'])}, "
                f"{_date(pt['tx_date'])})? (yes / no / the amount it covered)")
        yield {"kind": "on_behalf", "tx_id": pt["tx_id"], "link_id": l["link_id"], "line": line,
               "share_minor": share}


def _tag_items(conn, accounts, ask_below):
    marks = ",".join("?" * len(accounts))
    rows = conn.execute(
        f"SELECT t.tx_id FROM transactions t WHERE t.state='assumed' AND t.account_id IN ({marks}) "
        f"AND {_NOT_TRANSFER} AND coalesce((SELECT max(x.confidence) FROM transaction_tags x JOIN tags g USING (tag) "
        f"    WHERE x.tx_id=t.tx_id AND g.kind='category'), 0) < ? ORDER BY t.tx_date, t.tx_id",
        accounts + [ask_below]).fetchall()
    for r in rows:
        t = _tx(conn, r["tx_id"])
        verb = "paid" if t["amount_minor"] < 0 else "received"
        guess = ", ".join(_cats(conn, t["tx_id"])) or "no idea"
        line = (f"{_date(t['tx_date'])} · {format_inr(abs(t['amount_minor']))} {verb} · "
                f"{t['cp_name'] or 'unknown'} · {_acct(conn, t['account_id'])}\n"
                f"   Guess: {guess}" + (f" ({t['summary']})" if t["summary"] else "") + ". Right? A tag or a note.")
        yield {"kind": "tag", "tx_id": t["tx_id"], "link_id": None, "line": line}


def compose(conn, user_id, actor, ask_below=0.6, max_items=10):
    """Gather what to ask `user_id` into one numbered message. Returns None when there's nothing."""
    accounts = [r[0] for r in conn.execute("SELECT account_id FROM bank_accounts WHERE user_id=?", (user_id,))]
    if not accounts:
        return None
    items = []
    for gen in (_link_items(conn, accounts), _on_behalf_items(conn, user_id, accounts),
                _tag_items(conn, accounts, ask_below)):
        for it in gen:
            if len(items) >= max_items:
                break
            items.append(it)
    if not items:
        return None
    batch = "q_" + secrets.token_hex(3)
    now = ledger._now(conn)
    vocab = ", ".join(r[0] for r in conn.execute("SELECT tag FROM tags WHERE kind='category' ORDER BY tag"))
    lines = [f"HearthLedger has {len(items)} question{'s' if len(items) > 1 else ''} for "
             f"{_first_name(conn, user_id)} (ref {batch}):"]
    with transaction(conn):
        for n, it in enumerate(items, 1):
            it["item"] = n
            lines.append(f"{n}. {it['line']}")
            proposal = {"line": it["line"]}
            if "share_minor" in it:
                proposal["share_minor"] = it["share_minor"]
            conn.execute("INSERT INTO questions (tx_id, user_id, channel, batch_id, asked_at, kind, item_no, "
                         "link_id, proposal) VALUES (?,?,?,?,?,?,?,?,?)",
                         (it["tx_id"], user_id, "whatsapp", batch, now, it["kind"], n, it["link_id"],
                          json.dumps(proposal, ensure_ascii=False)))
            if it["kind"] == "tag":
                conn.execute("UPDATE transactions SET state='asked', updated_by=?, updated_at=? WHERE tx_id=?",
                             (actor, now, it["tx_id"]))
    lines += ["", "Reply like: 1 dining, 2 yes, 3 no.", f"Tags: {vocab}."]
    ref = conn.execute("SELECT whatsapp_ref FROM users WHERE user_id=?", (user_id,)).fetchone()[0]
    return {"batch_id": batch, "user_id": user_id, "whatsapp_ref": ref, "text": "\n".join(lines),
            "items": [{k: it[k] for k in ("item", "kind", "tx_id", "link_id")} for it in items]}


def answer(conn, batch_id, item, actor, tags=None, summary=None, keep=False, yes=None, share_minor=None, text=None):
    """Record a user's answer to one item and apply it."""
    q = conn.execute("SELECT * FROM questions WHERE batch_id=? AND item_no=?", (batch_id, item)).fetchone()
    if not q:
        raise LedgerError(f"no item {item} in batch {batch_id}")
    if q["answered_at"]:
        raise LedgerError(f"item {item} of {batch_id} was already answered")
    proposal = json.loads(q["proposal"] or "{}")
    with transaction(conn):
        if q["kind"] == "tag":
            if not tags and not keep and summary is None:
                raise LedgerError("say what it is: tags, a summary, or keep")
            new = list(tags) if tags else _cats(conn, q["tx_id"])
            before = {r[0] for r in conn.execute("SELECT value FROM assumptions WHERE tx_id=? AND field='tag' "
                                                 "AND outcome IS NULL", (q["tx_id"],))}
            ledger.apply_batch(conn, [{"tx_id": q["tx_id"], "tags": new, "summary": summary, "source": "user"}],
                               actor=actor)
            for v in before:
                conn.execute("UPDATE assumptions SET outcome=? WHERE tx_id=? AND field='tag' AND value=? "
                             "AND outcome IS NULL", ("kept" if v in new else "corrected", q["tx_id"], v))
        elif q["kind"] == "link":
            if yes is None:
                raise LedgerError("a transfer question needs yes or no")
            linker.set_link_status(conn, q["link_id"], "confirmed" if yes else "rejected", actor=actor)
        else:
            if yes is None:
                raise LedgerError("an on-behalf question needs yes or no (and optionally the amount)")
            if yes:
                linker.add_on_behalf(conn, q["tx_id"], q["link_id"], share_minor or proposal["share_minor"], actor)
        conn.execute("UPDATE questions SET answer=?, answered_at=? WHERE question_id=?",
                     (text if text is not None else ("yes" if yes else "no" if yes is False else "answered"),
                      ledger._now(conn), q["question_id"]))
    return {"batch_id": batch_id, "item": item, "kind": q["kind"], "tx_id": q["tx_id"]}


def cancel(conn, batch_id, actor):
    """Withdraw a batch nobody has answered (e.g. it could not be sent); its rows can be asked again."""
    rows = conn.execute("SELECT question_id, kind, tx_id, answered_at FROM questions WHERE batch_id=?",
                        (batch_id,)).fetchall()
    if not rows:
        raise LedgerError(f"no batch {batch_id}")
    if any(r["answered_at"] for r in rows):
        raise LedgerError(f"batch {batch_id} already has answers; answer the rest instead")
    now = ledger._now(conn)
    with transaction(conn):
        for r in rows:
            if r["kind"] == "tag":
                conn.execute("UPDATE transactions SET state='assumed', updated_by=?, updated_at=? "
                             "WHERE tx_id=? AND state='asked'", (actor, now, r["tx_id"]))
        conn.execute("DELETE FROM questions WHERE batch_id=?", (batch_id,))
    return {"cancelled": len(rows)}


def list_batches(conn, open_only=False):
    rows = conn.execute(
        "SELECT batch_id, user_id, min(asked_at) asked_at, count(*) items, sum(answered_at IS NULL) open "
        "FROM questions GROUP BY batch_id, user_id " + ("HAVING open > 0 " if open_only else "") +
        "ORDER BY asked_at").fetchall()
    return [dict(r) for r in rows]


def show_batch(conn, batch_id):
    rows = conn.execute("SELECT item_no, kind, tx_id, link_id, proposal, answer, answered_at FROM questions "
                        "WHERE batch_id=? ORDER BY item_no", (batch_id,)).fetchall()
    if not rows:
        raise LedgerError(f"no batch {batch_id}")
    return {"batch_id": batch_id, "items": [
        {"item": r["item_no"], "kind": r["kind"], "tx_id": r["tx_id"], "link_id": r["link_id"],
         "line": json.loads(r["proposal"] or "{}").get("line"), "answer": r["answer"],
         "answered": r["answered_at"] is not None} for r in rows]}


# ------------------------------------------------------------------ period report

def _month_range(month):
    m = _MONTH.match(month or "")
    if not m:
        raise LedgerError("month must be YYYY-MM")
    y, mo = int(m.group(1)), int(m.group(2))
    start = datetime.date(y, mo, 1)
    end = (start.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)
    return start, end


def report(conn, month, user_id=None, group_id=None):
    """Numbers for the period summary (S4.7). The agent writes the prose."""
    start, end = _month_range(month)
    prev_end = start - datetime.timedelta(days=1)
    prev_start = prev_end.replace(day=1)
    cur = linker.spend(conn, group_id=group_id, user_id=user_id, date_from=start.isoformat(), date_to=end.isoformat())
    prev = linker.spend(conn, group_id=group_id, user_id=user_id, date_from=prev_start.isoformat(),
                        date_to=prev_end.isoformat())
    if user_id:
        scope, args = "t.account_id IN (SELECT account_id FROM bank_accounts WHERE user_id=?)", [user_id]
    elif group_id:
        scope, args = "t.account_id IN (SELECT account_id FROM group_accounts WHERE group_id=?)", [group_id]
    else:
        scope, args = "1=1", []
    period = [start.isoformat(), end.isoformat()]
    top = conn.execute(
        f"SELECT t.tx_id, t.tx_date, t.amount_minor, t.summary, c.name FROM transactions t "
        f"LEFT JOIN counterparties c USING (counterparty_id) WHERE {scope} AND t.tx_date BETWEEN ? AND ? "
        f"AND t.amount_minor < 0 AND {_NOT_TRANSFER} ORDER BY t.amount_minor, t.tx_date LIMIT 5",
        args + period).fetchall()
    states = dict(conn.execute(f"SELECT t.state, count(*) FROM transactions t WHERE {scope} "
                               f"AND t.tx_date BETWEEN ? AND ? GROUP BY t.state", args + period).fetchall())
    return {"period": {"from": period[0], "to": period[1]},
            "spend_by_tag": cur["by_tag"], "spend_by_user": cur["by_user"],
            "income": sum(cur["income_by_user"].values()),
            "previous_spend_by_tag": prev["by_tag"],
            "top_spends": [{"tx_id": r["tx_id"], "date": r["tx_date"], "amount_minor": -r["amount_minor"],
                            "counterparty": r["name"], "summary": r["summary"], "tags": _cats(conn, r["tx_id"])}
                           for r in top],
            "rows": {s: states.get(s, 0) for s in ("new", "assumed", "asked", "confirmed")}}
