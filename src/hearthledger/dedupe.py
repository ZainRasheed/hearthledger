"""Dedupe key for transactions (LLD §4)."""

import hashlib
import re

_PUNCT = re.compile(r"[^\w\s]|_")


def normalise_narration(text):
    s = _PUNCT.sub(" ", (text or "").lower())
    return " ".join(s.split())


def make_key(account_id, tx_date, amount_minor, balance_minor, narration, reference, ordinal=None):
    """sha256 over the fields that identify one transaction.

    The running balance separates identical same-day rows; when a statement has no balance
    column, the row's ordinal among identical rows (see assign_ordinals) is used instead.
    """
    if balance_minor is not None:
        disc = f"bal:{balance_minor}"
    elif ordinal is not None:
        disc = f"ord:{ordinal}"
    else:
        raise ValueError("need balance_minor or ordinal")
    parts = [account_id, tx_date, str(amount_minor), disc,
             normalise_narration(narration), (reference or "").strip()]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def assign_ordinals(rows):
    """Set row['ordinal'] = how many identical rows (date, amount, narration, ref) came before it."""
    seen = {}
    for row in rows:
        k = (row["tx_date"], row["amount_minor"], normalise_narration(row.get("narration")),
             (row.get("reference") or "").strip())
        row["ordinal"] = seen.get(k, 0)
        seen[k] = row["ordinal"] + 1
    return rows
