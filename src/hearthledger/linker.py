"""Transfer linking and effective spend (LLD §5, ADR 0003).

A transfer is two rows: money leaving one ledger account and arriving in another. Linked
transfers are neither spend nor income. An on-behalf link moves part of a merchant payment to
the user who paid the payer back.
"""

from collections import defaultdict
from datetime import date, timedelta
import json
import re

from .ledger import LedgerError, account_owner, transaction

TRANSFER_CHANNELS = {"upi", "neft", "imps", "rtgs"}
SYSTEM_TAG = {"self_transfer": "transfer:self", "user_to_user": "transfer:user"}


def _days(a, b):
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def _owners(conn):
    """account_id -> (user_id, last4, first name)."""
    out = {}
    for r in conn.execute("SELECT a.account_id, a.user_id, a.last4, u.display_name "
                          "FROM bank_accounts a JOIN users u USING (user_id)"):
        first = (r["display_name"].split() or [""])[0].lower()
        out[r["account_id"]] = (r["user_id"], r["last4"], first)
    return out


def _mentions(narration, last4, first_name):
    text = (narration or "").lower()
    if last4 and last4 in text:
        return True
    return len(first_name) >= 3 and re.search(rf"\b{re.escape(first_name)}\b", text) is not None


def candidates(conn, today, window_days=60, max_day_gap=2):
    """Scored (out, in) pairs among unlinked rows in the window."""
    since = (date.fromisoformat(today) - timedelta(days=window_days)).isoformat()
    rows = [dict(r) for r in conn.execute(
        "SELECT tx_id, account_id, tx_date, amount_minor, reference, channel, narration_raw "
        "FROM transactions t WHERE tx_date >= ? AND NOT EXISTS ("
        "  SELECT 1 FROM transfer_links l WHERE l.status != 'rejected' AND l.kind != 'on_behalf' "
        "  AND (l.out_tx_id = t.tx_id OR l.in_tx_id = t.tx_id))", (since,))]
    outs = [r for r in rows if r["amount_minor"] < 0]
    ins = [r for r in rows if r["amount_minor"] > 0]
    pairs = [(o, i) for o in outs for i in ins
             if -o["amount_minor"] == i["amount_minor"] and o["account_id"] != i["account_id"]
             and _days(o["tx_date"], i["tx_date"]) <= max_day_gap]
    per_out, per_in = defaultdict(int), defaultdict(int)
    for o, i in pairs:
        per_out[o["tx_id"]] += 1
        per_in[i["tx_id"]] += 1

    owners = _owners(conn)
    scored = []
    for o, i in pairs:
        o_user, o_last4, o_name = owners[o["account_id"]]
        i_user, i_last4, i_name = owners[i["account_id"]]
        ev, score = [], 0.0
        if o["reference"] and o["reference"] == i["reference"]:
            score += 0.6; ev.append("same_reference")
        if o["tx_date"] == i["tx_date"]:
            score += 0.2; ev.append("same_day")
        if _mentions(o["narration_raw"], i_last4, i_name) or _mentions(i["narration_raw"], o_last4, o_name):
            score += 0.2; ev.append("names_other_side")
        if {(o["channel"] or "").lower(), (i["channel"] or "").lower()} <= TRANSFER_CHANNELS:
            score += 0.1; ev.append("transfer_channel")
        if per_out[o["tx_id"]] == 1 and per_in[i["tx_id"]] == 1:
            score += 0.1; ev.append("unique_pair")
        kind = "self_transfer" if o_user == i_user else "user_to_user"
        scored.append({"out": o["tx_id"], "in": i["tx_id"], "kind": kind,
                       "score": round(min(1.0, score), 4), "evidence": ev})
    return scored


def link(conn, today=None, window_days=60, max_day_gap=2, confirm_at=0.8, propose_at=0.5, actor="linker"):
    """Create transfer links: best pairs first, each row used once. Returns counts."""
    today = today or date.today().isoformat()
    scored = sorted(candidates(conn, today, window_days, max_day_gap), key=lambda c: -c["score"])
    used, made = set(), {"confirmed": 0, "proposed": 0}
    with transaction(conn):
        for c in scored:
            if c["score"] < propose_at or c["out"] in used or c["in"] in used:
                continue
            status = "confirmed" if c["score"] >= confirm_at else "proposed"
            conn.execute("INSERT INTO transfer_links (kind, out_tx_id, in_tx_id, confidence, status, actor, evidence) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (c["kind"], c["out"], c["in"], c["score"], status, actor, json.dumps(c["evidence"])))
            if status == "confirmed":
                for tx in (c["out"], c["in"]):
                    conn.execute("INSERT INTO transaction_tags (tx_id, tag, source, confidence, actor) "
                                 "VALUES (?,?,'linker',?,?) ON CONFLICT DO NOTHING",
                                 (tx, SYSTEM_TAG[c["kind"]], c["score"], actor))
            used.update((c["out"], c["in"]))
            made[status] += 1
    return made


def add_on_behalf(conn, paid_tx_id, transfer_link_id, share_minor, actor):
    """Record that the payer in a user-to-user transfer bore `share_minor` of `paid_tx_id`."""
    t = conn.execute("SELECT * FROM transfer_links WHERE link_id=?", (transfer_link_id,)).fetchone()
    if not t or t["kind"] != "user_to_user" or t["status"] != "confirmed" or t["in_tx_id"] is None:
        raise LedgerError("needs a confirmed two-sided user-to-user transfer")
    paid = conn.execute("SELECT account_id, amount_minor FROM transactions WHERE tx_id=?", (paid_tx_id,)).fetchone()
    if not paid or paid["amount_minor"] >= 0:
        raise LedgerError("the original payment must be a debit")
    in_tx = conn.execute("SELECT account_id, amount_minor FROM transactions WHERE tx_id=?", (t["in_tx_id"],)).fetchone()
    out_acc = conn.execute("SELECT account_id FROM transactions WHERE tx_id=?", (t["out_tx_id"],)).fetchone()[0]
    payer = account_owner(conn, paid["account_id"])
    if payer != account_owner(conn, in_tx["account_id"]):
        raise LedgerError("the payment must belong to the user who was paid back")
    if account_owner(conn, out_acc) == payer:
        raise LedgerError("the repayer must be a different user")
    already = conn.execute("SELECT coalesce(sum(share_minor),0) FROM transfer_links "
                           "WHERE kind='on_behalf' AND status='confirmed' AND paid_tx_id=?",
                           (paid_tx_id,)).fetchone()[0]
    if not 0 < share_minor <= in_tx["amount_minor"] or already + share_minor > -paid["amount_minor"]:
        raise LedgerError("share must be positive and within both the payment and the transfer")
    with transaction(conn):
        conn.execute("INSERT INTO transfer_links (kind, out_tx_id, in_tx_id, paid_tx_id, share_minor, "
                     "confidence, status, actor) VALUES ('on_behalf',?,?,?,?,1.0,'confirmed',?)",
                     (t["out_tx_id"], t["in_tx_id"], paid_tx_id, share_minor, actor))
        conn.execute("INSERT INTO transaction_tags (tx_id, tag, source, confidence, actor) "
                     "VALUES (?, 'on-behalf', 'linker', 1.0, ?) ON CONFLICT DO NOTHING", (paid_tx_id, actor))


def spend(conn, group_id=None, user_id=None, date_from=None, date_to=None):
    """Effective spend and income in paise, by user and by category tag (LLD §5.4)."""
    if group_id:
        scope = "t.account_id IN (SELECT account_id FROM group_accounts WHERE group_id=:g)"
    elif user_id:
        scope = "t.account_id IN (SELECT account_id FROM bank_accounts WHERE user_id=:u)"
    else:
        scope = "1=1"
    rows = conn.execute(
        f"SELECT t.tx_id, t.amount_minor, a.user_id, "
        f" (SELECT group_concat(x.tag) FROM transaction_tags x JOIN tags g USING (tag) "
        f"  WHERE x.tx_id=t.tx_id AND g.kind='category') AS cats "
        f"FROM transactions t JOIN bank_accounts a USING (account_id) "
        f"WHERE {scope} AND (:f IS NULL OR t.tx_date >= :f) AND (:t IS NULL OR t.tx_date <= :t) "
        f"AND NOT EXISTS (SELECT 1 FROM transfer_links l WHERE l.status='confirmed' "
        f"  AND l.kind IN ('self_transfer','user_to_user') AND t.tx_id IN (l.out_tx_id, l.in_tx_id))",
        {"g": group_id, "u": user_id, "f": date_from, "t": date_to}).fetchall()

    by_user, by_tag, income = defaultdict(int), defaultdict(int), defaultdict(int)
    for r in rows:
        tag = (r["cats"] or "untagged").split(",")[0]
        if r["amount_minor"] > 0:
            income[r["user_id"]] += r["amount_minor"]
            continue
        cost = -r["amount_minor"]
        for share in conn.execute(
                "SELECT l.share_minor, a.user_id FROM transfer_links l "
                "JOIN transactions o ON o.tx_id = l.out_tx_id JOIN bank_accounts a ON a.account_id = o.account_id "
                "WHERE l.kind='on_behalf' AND l.status='confirmed' AND l.paid_tx_id=?", (r["tx_id"],)):
            by_user[share["user_id"]] += share["share_minor"]
            cost -= share["share_minor"]
        if cost:
            by_user[r["user_id"]] += cost
        by_tag[tag] += -r["amount_minor"]
    return {"by_user": {k: v for k, v in by_user.items() if v},
            "by_tag": dict(by_tag), "income_by_user": dict(income)}
