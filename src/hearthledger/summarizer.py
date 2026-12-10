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

# channel -> (tag, summary, sign the row must have: -1 debit, 1 credit, narration pattern). The rail
# classifier is deliberately loose; a rule tag also needs this stricter, anchored pattern.
RULES = {"interest": ("income", "Interest credit", 1, re.compile(r"(^|:)\s*int\.?\s*pd\b", re.I)),
         "charge": ("fees", "Bank charge", -1, re.compile(
             r"^(?!.*recharge).*(\bchrg\b|\bchgs\b|\bcharges?\b|\bgst\b|sms\s+alert|ecs\s+return)", re.I)),
         "atm": ("cash", "ATM withdrawal", -1, re.compile(r"^(atm|atw|nwd|cash\s+wdl)", re.I))}
RULE_CONFIDENCE = 0.95
HISTORY_FROM_USER = 0.9          # the same person confirmed this counterparty's tag
HISTORY_CONSISTENT = 0.7         # at least 3 earlier confident tags (user, rule, model >= 0.8), all the same
CONSISTENT_MIN_ROWS = 3
EVIDENCE_MODEL_CONFIDENCE = 0.8
PERSON_AMOUNT_TOLERANCE = 0.1    # a person's confirmed tag is reused only for a similar amount
NAME_MAX = 30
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

def _owner_accounts(conn, account_id):
    return [r[0] for r in conn.execute(
        "SELECT account_id FROM bank_accounts WHERE user_id=(SELECT user_id FROM bank_accounts WHERE account_id=?)",
        (account_id,))]


def _history_guess(conn, tx):
    """(tags, confidence, reason) from earlier rows of the same counterparty, direction and person.
    Never copies summaries, never uses other people's rows, never counts unsure or history-made tags."""
    if not tx["counterparty_id"]:
        return None
    kind = conn.execute("SELECT kind FROM counterparties WHERE counterparty_id=?", (tx["counterparty_id"],)).fetchone()
    person = kind is not None and kind[0] == "person"
    mine = _owner_accounts(conn, tx["account_id"])
    marks = ",".join("?" * len(mine))
    same = (f"t.counterparty_id=? AND t.tx_id != ? AND t.account_id IN ({marks}) "
            f"AND (t.amount_minor < 0) = (? < 0) AND " + _NOT_TRANSFER)
    args = [tx["counterparty_id"], tx["tx_id"], *mine, tx["amount_minor"]]
    for r in conn.execute(
            f"SELECT t.tx_id, t.amount_minor FROM transactions t WHERE {same} AND t.state='confirmed' "
            "AND EXISTS (SELECT 1 FROM transaction_tags x JOIN tags g USING (tag) "
            "            WHERE x.tx_id=t.tx_id AND g.kind='category' AND x.source='user') "
            "ORDER BY t.tx_date DESC, t.tx_id DESC", args):
        if person and abs(abs(r["amount_minor"]) - abs(tx["amount_minor"])) > PERSON_AMOUNT_TOLERANCE * abs(r["amount_minor"]):
            continue
        return (_cats(conn, r["tx_id"]), HISTORY_FROM_USER, "same counterparty, tag confirmed by this person before")
    if person:
        return None                      # payments to people vary too much to infer from guesses
    sets = []
    for r in conn.execute(f"SELECT t.tx_id FROM transactions t WHERE {same} AND t.state IN ('assumed','confirmed')",
                          args).fetchall():
        tags = conn.execute("SELECT x.tag, x.source, x.confidence FROM transaction_tags x JOIN tags g USING (tag) "
                            "WHERE x.tx_id=? AND g.kind='category' ORDER BY x.tag", (r["tx_id"],)).fetchall()
        if tags and all(t["source"] in ("user", "rule") or
                        (t["source"] == "model" and t["confidence"] >= EVIDENCE_MODEL_CONFIDENCE) for t in tags):
            sets.append(tuple(t["tag"] for t in tags))
    if len(sets) >= CONSISTENT_MIN_ROWS and len(set(sets)) == 1:
        return (list(sets[0]), HISTORY_CONSISTENT, f"same counterparty, {len(sets)} earlier confident tags agree")
    return None


def auto_tag(conn, actor, limit=None):
    """Tag 'new' rows that rules or history settle, without the model. Returns counts."""
    rows = conn.execute(
        f"SELECT t.tx_id, t.account_id, t.amount_minor, t.channel, t.counterparty_id, t.narration_raw "
        f"FROM transactions t WHERE t.state='new' AND {_NOT_TRANSFER} ORDER BY t.tx_date, t.tx_id"
        + (" LIMIT ?" if limit else ""), ((limit,) if limit else ())).fetchall()
    items, counts = [], Counter()
    for tx in rows:
        rule = RULES.get(tx["channel"] or "")
        if rule and (tx["amount_minor"] > 0) == (rule[2] > 0) and rule[3].search(tx["narration_raw"] or ""):
            items.append({"tx_id": tx["tx_id"], "tags": [rule[0]], "summary": rule[1], "source": "rule",
                          "confidence": RULE_CONFIDENCE, "reason": f"bank rail: {tx['channel']}"})
            counts["rule"] += 1
            continue
        guess = _history_guess(conn, tx)
        if guess:
            tags, conf, reason = guess
            items.append({"tx_id": tx["tx_id"], "tags": tags, "source": "history", "confidence": conf,
                          "reason": reason})
            counts["history"] += 1
    if items:
        ledger.apply_batch(conn, items, actor=actor)
    left = conn.execute(f"SELECT count(*) FROM transactions t WHERE t.state='new' AND {_NOT_TRANSFER}").fetchone()[0]
    return {"rule": counts["rule"], "history": counts["history"], "left": left}


def pending_with_hints(conn, limit=25):
    """`pending` rows plus what this person's earlier rows say about the counterparty: tags they
    confirmed, and tags that are only guesses (the model's or history's)."""
    out = []
    for p in ledger.pending(conn, limit=limit):
        cp_id = conn.execute("SELECT counterparty_id FROM transactions WHERE tx_id=?", (p["tx_id"],)).fetchone()[0]
        p["amount"] = _amount(p["amount_minor"])
        p["counterparty"] = None
        p["history"] = {"confirmed_tags": {}, "guessed_tags": {}, "last_summary": None}
        if cp_id:
            cp = conn.execute("SELECT name, kind FROM counterparties WHERE counterparty_id=?", (cp_id,)).fetchone()
            p["counterparty"] = {"name": cp["name"], "kind": cp["kind"]}
            mine = _owner_accounts(conn, p["account_id"])
            marks = ",".join("?" * len(mine))
            for r in conn.execute(
                    f"SELECT x.tag, x.source = 'user' AS confirmed, count(*) n FROM transactions t "
                    f"JOIN transaction_tags x USING (tx_id) JOIN tags g ON g.tag=x.tag "
                    f"WHERE t.counterparty_id=? AND t.tx_id != ? AND t.account_id IN ({marks}) AND g.kind='category' "
                    f"GROUP BY x.tag, confirmed ORDER BY n DESC, x.tag", [cp_id, p["tx_id"], *mine]):
                p["history"]["confirmed_tags" if r["confirmed"] else "guessed_tags"][r["tag"]] = r["n"]
            last = conn.execute(f"SELECT summary FROM transactions WHERE counterparty_id=? AND tx_id != ? "
                                f"AND account_id IN ({marks}) AND summary IS NOT NULL "
                                f"ORDER BY tx_date DESC, tx_id DESC LIMIT 1", [cp_id, p["tx_id"], *mine]).fetchone()
            p["history"]["last_summary"] = last[0] if last else None
        out.append(p)
    return out


# ------------------------------------------------------------------ questions

_HANDLE = re.compile(r"\S+@\S+")
_DIGITS = re.compile(r"\d{5,}")
_REF = re.compile(r"\(?\s*ref\s*q_\w*\)?", re.I)


def _display(text):
    """A counterparty name or summary as it may appear in a message: no UPI handles or long digit
    runs (phone and account numbers), no forged batch refs, one short line."""
    t = " ".join(str(text or "").split())
    t = _HANDLE.sub("UPI payee", t)
    t = _DIGITS.sub("…", t)
    t = _REF.sub("", t).strip()
    return (t[:NAME_MAX - 1].rstrip() + "…") if len(t) > NAME_MAX else (t or "unknown")


def _acct(conn, account_id):
    a = conn.execute("SELECT label, last4 FROM bank_accounts WHERE account_id=?", (account_id,)).fetchone()
    return f"{_display(a['label'] or 'account')} ••{a['last4']}"


def _tx(conn, tx_id):
    return conn.execute(
        "SELECT t.*, c.name AS cp_name, c.kind AS cp_kind FROM transactions t "
        "LEFT JOIN counterparties c USING (counterparty_id) WHERE t.tx_id=?", (tx_id,)).fetchone()


def _first_name(conn, user_id):
    return _display(conn.execute("SELECT display_name FROM users WHERE user_id=?", (user_id,)).fetchone()[0].split()[0])


def _in(xs):
    return ",".join("?" * len(xs))


def _link_items(conn, mine, group_accts):
    """Proposed transfers whose paying side is this person's shared account; the other side, if any,
    must be shared into the group too (so the message reveals nothing private)."""
    rows = conn.execute(
        f"SELECT l.link_id, l.out_tx_id, l.in_tx_id FROM transfer_links l "
        f"JOIN transactions o ON o.tx_id=l.out_tx_id LEFT JOIN transactions i ON i.tx_id=l.in_tx_id "
        f"WHERE l.status='proposed' AND l.kind != 'on_behalf' AND o.account_id IN ({_in(mine)}) "
        f"AND (i.tx_id IS NULL OR i.account_id IN ({_in(group_accts)})) "
        f"AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.link_id=l.link_id AND q.kind='link' AND q.answered_at IS NULL) "
        f"ORDER BY o.tx_date, l.link_id", mine + group_accts).fetchall()
    for r in rows:
        o = _tx(conn, r["out_tx_id"])
        i = _tx(conn, r["in_tx_id"]) if r["in_tx_id"] else None
        line = (f"Same money moving? {_date(o['tx_date'])} {format_inr(-o['amount_minor'])} from "
                f"{_acct(conn, o['account_id'])}" + (f" to {_acct(conn, i['account_id'])} on {_date(i['tx_date'])}"
                                                     if i else "") + " (yes/no)")
        yield {"kind": "link", "tx_id": o["tx_id"], "link_id": r["link_id"], "line": line}


def _shared_already(conn, paid_tx_id):
    return conn.execute("SELECT coalesce(sum(share_minor),0) FROM transfer_links WHERE kind='on_behalf' "
                        "AND status='confirmed' AND paid_tx_id=?", (paid_tx_id,)).fetchone()[0]


def _on_behalf_items(conn, mine, group_accts):
    """For each confirmed repayment into this person's shared account, the best payment it may have
    covered. One question per payment per batch; amounts already shared are taken off."""
    links = conn.execute(
        f"SELECT l.link_id, l.out_tx_id, l.in_tx_id FROM transfer_links l "
        f"JOIN transactions i ON i.tx_id=l.in_tx_id JOIN transactions o ON o.tx_id=l.out_tx_id "
        f"WHERE l.kind='user_to_user' AND l.status='confirmed' AND i.account_id IN ({_in(mine)}) "
        f"AND o.account_id IN ({_in(group_accts)}) "
        f"AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.link_id=l.link_id AND q.kind='on_behalf') "
        f"ORDER BY i.tx_date", mine + group_accts).fetchall()
    used = set()
    for l in links:
        i, o = _tx(conn, l["in_tx_id"]), _tx(conn, l["out_tx_id"])
        drawn = conn.execute("SELECT coalesce(sum(share_minor),0) FROM transfer_links WHERE kind='on_behalf' "
                             "AND status='confirmed' AND out_tx_id=? AND in_tx_id=?",
                             (l["out_tx_id"], l["in_tx_id"])).fetchone()[0]
        left_on_transfer = i["amount_minor"] - drawn
        if left_on_transfer <= 0:
            continue
        earliest = (datetime.date.fromisoformat(i["tx_date"]) - datetime.timedelta(days=ON_BEHALF_DAYS)).isoformat()
        cands = []
        for c in conn.execute(
                f"SELECT t.tx_id, t.tx_date, t.amount_minor FROM transactions t LEFT JOIN counterparties c USING (counterparty_id) "
                f"WHERE t.account_id IN ({_in(mine)}) AND t.amount_minor < 0 AND -t.amount_minor >= ? "
                f"AND t.tx_date BETWEEN ? AND ? AND coalesce(c.kind,'unknown') IN ('merchant','unknown') "
                f"AND {_NOT_TRANSFER}", mine + [i["amount_minor"], earliest, i["tx_date"]]):
            unshared = -c["amount_minor"] - _shared_already(conn, c["tx_id"])
            if unshared > 0 and c["tx_id"] not in used:
                cands.append((c, unshared))
        if not cands:
            continue
        c, unshared = min(cands, key=lambda cu: (-cu[0]["amount_minor"] - i["amount_minor"],
                                                 (datetime.date.fromisoformat(i["tx_date"]) -
                                                  datetime.date.fromisoformat(cu[0]["tx_date"])).days, cu[0]["tx_id"]))
        used.add(c["tx_id"])
        pt = _tx(conn, c["tx_id"])
        payer = _first_name(conn, ledger.account_owner(conn, o["account_id"]))
        share = min(left_on_transfer, unshared)
        note = f"; {format_inr(unshared)} of it not yet shared" if unshared < -pt["amount_minor"] else ""
        line = (f"Was {payer}'s {format_inr(i['amount_minor'])} on {_date(i['tx_date'])} for "
                f"{_display(pt['cp_name'] or pt['summary'])} ({format_inr(-pt['amount_minor'])}, "
                f"{_date(pt['tx_date'])}{note})? (yes / no / the amount it covered)")
        yield {"kind": "on_behalf", "tx_id": pt["tx_id"], "link_id": l["link_id"], "line": line, "share_minor": share}


def _tag_items(conn, mine, ask_below):
    rows = conn.execute(
        f"SELECT t.tx_id FROM transactions t WHERE t.state='assumed' AND t.account_id IN ({_in(mine)}) "
        f"AND {_NOT_TRANSFER} "
        f"AND NOT EXISTS (SELECT 1 FROM transfer_links l WHERE l.status='proposed' AND t.tx_id IN (l.out_tx_id, l.in_tx_id)) "
        f"AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.tx_id=t.tx_id AND q.kind='tag' AND q.answered_at IS NOT NULL) "
        f"AND coalesce((SELECT max(x.confidence) FROM transaction_tags x JOIN tags g USING (tag) "
        f"    WHERE x.tx_id=t.tx_id AND g.kind='category'), 0) < ? ORDER BY t.tx_date, t.tx_id",
        mine + [ask_below]).fetchall()
    for r in rows:
        t = _tx(conn, r["tx_id"])
        verb = "paid" if t["amount_minor"] < 0 else "received"
        guess = ", ".join(_cats(conn, t["tx_id"])) or "no idea"
        line = (f"{_date(t['tx_date'])} · {format_inr(abs(t['amount_minor']))} {verb} · "
                f"{_display(t['cp_name'])} · {_acct(conn, t['account_id'])}\n"
                f"   Guess: {guess}" + (f" ({_display(t['summary'])})" if t["summary"] else "") +
                ". Right? A tag or a note.")
        yield {"kind": "tag", "tx_id": t["tx_id"], "link_id": None, "line": line}


def compose(conn, user_id, group_id, actor, ask_below=0.6, max_items=10):
    """One numbered message for `user_id`, to be sent in `group_id`'s chat. Only accounts this person
    shared into that group are asked about. Returns None when there's nothing to ask."""
    if not conn.execute("SELECT 1 FROM group_members WHERE group_id=? AND user_id=?", (group_id, user_id)).fetchone():
        return None
    group_accts = [r[0] for r in conn.execute("SELECT account_id FROM group_accounts WHERE group_id=?", (group_id,))]
    mine = [r[0] for r in conn.execute(
        f"SELECT account_id FROM bank_accounts WHERE user_id=? AND account_id IN ({_in(group_accts)})",
        [user_id] + group_accts)] if group_accts else []
    if not mine:
        return None
    items = []
    for gen in (_link_items(conn, mine, group_accts), _on_behalf_items(conn, mine, group_accts),
                _tag_items(conn, mine, ask_below)):
        for it in gen:
            if len(items) >= max_items:
                break
            items.append(it)
    if not items:
        return None
    batch = "q_" + secrets.token_hex(4)
    now = ledger._now(conn)
    vocab = ", ".join(r[0] for r in conn.execute("SELECT tag FROM tags WHERE kind='category' ORDER BY tag"))
    lines = [f"HearthLedger has {len(items)} question{'s' if len(items) > 1 else ''} for "
             f"{_first_name(conn, user_id)} (ref {batch}):"]
    with transaction(conn):
        for n, it in enumerate(items, 1):
            it["item"] = n
            lines.append(f"{n}. {it['line']}")
            proposal = {"line": it["line"], "group_id": group_id}
            if "share_minor" in it:
                proposal["share_minor"] = it["share_minor"]
            conn.execute("INSERT INTO questions (tx_id, user_id, channel, batch_id, asked_at, kind, item_no, "
                         "link_id, proposal) VALUES (?,?,?,?,?,?,?,?,?)",
                         (it["tx_id"], user_id, "whatsapp", batch, now, it["kind"], n, it["link_id"],
                          json.dumps(proposal, ensure_ascii=False)))
            if it["kind"] == "tag":
                conn.execute("UPDATE transactions SET state='asked', updated_by=?, updated_at=? WHERE tx_id=?",
                             (actor, now, it["tx_id"]))
    lines += ["", f"Reply quoting this message, like: 1 dining, 2 yes, 3 no.", f"Tags: {vocab}."]
    return {"batch_id": batch, "user_id": user_id, "group_id": group_id, "text": "\n".join(lines),
            "items": [{k: it[k] for k in ("item", "kind", "tx_id", "link_id")} for it in items]}


def answer(conn, batch_id, item, by, actor, tags=None, summary=None, keep=False, yes=None, share_minor=None,
           text=None):
    """Record `by`'s answer to one item of their own batch and apply it."""
    q = conn.execute("SELECT * FROM questions WHERE batch_id=? AND item_no=?", (batch_id, item)).fetchone()
    if not q:
        raise LedgerError(f"no item {item} in batch {batch_id}")
    if q["user_id"] != by:
        raise LedgerError(f"batch {batch_id} was for someone else; only they can answer it")
    if q["answered_at"]:
        raise LedgerError(f"item {item} of {batch_id} was already answered")
    proposal = json.loads(q["proposal"] or "{}")
    with transaction(conn):
        if q["kind"] == "tag":
            if yes is not None or share_minor is not None:
                raise LedgerError("a tag question takes tags, a note, or keep (not yes/no or an amount)")
            if not tags and not keep and summary is None:
                raise LedgerError("say what it is: tags, a note, or keep")
            current = _cats(conn, q["tx_id"])
            if keep and not tags and not current:
                raise LedgerError("there is no guess to keep; give a tag")
            if tags or keep:
                new = list(tags) if tags else current
                before = {r[0] for r in conn.execute("SELECT value FROM assumptions WHERE tx_id=? AND field='tag' "
                                                     "AND outcome IS NULL", (q["tx_id"],))}
                ledger.apply_batch(conn, [{"tx_id": q["tx_id"], "tags": new, "summary": summary, "source": "user"}],
                                   actor=actor)
                for v in before:
                    conn.execute("UPDATE assumptions SET outcome=? WHERE tx_id=? AND field='tag' AND value=? "
                                 "AND outcome IS NULL", ("kept" if v in new else "corrected", q["tx_id"], v))
            else:                        # a note only: the tags stay the model's guess
                if len(summary.split()) > ledger.SUMMARY_MAX_WORDS:
                    raise LedgerError(f"note longer than {ledger.SUMMARY_MAX_WORDS} words")
                conn.execute("UPDATE transactions SET summary=?, state='assumed', updated_by=?, updated_at=? "
                             "WHERE tx_id=?", (summary, actor, ledger._now(conn), q["tx_id"]))
        elif q["kind"] == "link":
            if tags or keep or summary is not None or share_minor is not None or yes is None:
                raise LedgerError("a transfer question takes yes or no only")
            l = conn.execute("SELECT * FROM transfer_links WHERE link_id=?", (q["link_id"],)).fetchone()
            if l["status"] != "proposed":
                raise LedgerError("this transfer changed since it was asked; nothing recorded")
            if yes and conn.execute(
                    "SELECT 1 FROM transfer_links WHERE status='confirmed' AND kind != 'on_behalf' AND link_id != ? "
                    "AND (out_tx_id IN (?, ?) OR in_tx_id IN (?, ?))",
                    (l["link_id"], l["out_tx_id"], l["in_tx_id"], l["out_tx_id"], l["in_tx_id"])).fetchone():
                raise LedgerError("one side of this transfer is already linked elsewhere; nothing recorded")
            linker.set_link_status(conn, q["link_id"], "confirmed" if yes else "rejected", actor=actor)
        else:
            if tags or keep or summary is not None or yes is None:
                raise LedgerError("an on-behalf question takes yes or no (and optionally the amount)")
            if yes:
                linker.add_on_behalf(conn, q["tx_id"], q["link_id"], share_minor or proposal["share_minor"], actor)
        conn.execute("UPDATE questions SET answer=?, answered_at=? WHERE question_id=?",
                     (text if text is not None else ("yes" if yes else "no" if yes is False else "answered"),
                      ledger._now(conn), q["question_id"]))
    return {"batch_id": batch_id, "item": item, "kind": q["kind"], "tx_id": q["tx_id"]}


def _withdraw(conn, rows, actor):
    now = ledger._now(conn)
    for r in rows:
        if r["kind"] == "tag":
            conn.execute("UPDATE transactions SET state='assumed', updated_by=?, updated_at=? "
                         "WHERE tx_id=? AND state='asked'", (actor, now, r["tx_id"]))
        conn.execute("DELETE FROM questions WHERE question_id=?", (r["question_id"],))


def cancel(conn, batch_id, actor):
    """Withdraw a batch nobody has answered (e.g. it could not be sent); its rows can be asked again."""
    rows = conn.execute("SELECT question_id, kind, tx_id, answered_at FROM questions WHERE batch_id=?",
                        (batch_id,)).fetchall()
    if not rows:
        raise LedgerError(f"no batch {batch_id}")
    if any(r["answered_at"] for r in rows):
        raise LedgerError(f"batch {batch_id} already has answers; answer the rest instead")
    with transaction(conn):
        _withdraw(conn, rows, actor)
    return {"cancelled": len(rows)}


def expire(conn, days, actor, now=None):
    """Withdraw questions nobody answered within `days`, so their rows can be asked again later."""
    now = now or ledger._now(conn)
    cutoff = (datetime.datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ") - datetime.timedelta(days=days)
              ).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute("SELECT question_id, kind, tx_id FROM questions WHERE answered_at IS NULL AND asked_at < ?",
                        (cutoff,)).fetchall()
    with transaction(conn):
        _withdraw(conn, rows, actor)
    return {"expired": len(rows)}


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
