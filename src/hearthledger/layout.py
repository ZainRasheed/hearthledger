"""A statement's layout with personal details masked, for diagnosing a new or changed format.

Words that commonly appear in statement headers stay readable; every other word becomes X's and
every digit becomes 9, so names, account numbers, references and amounts never leave the machine
in readable form, while the shape of the table (and of dates/amounts) is still visible.
"""

from functools import lru_cache
from importlib import resources
import re
import tomllib

_SEP = re.compile(r"([/\-:@.,()*#|\s])")

_BASE_WORDS = """
account accounts address amount amt and atm available bal balance bank branch brought by carried cash
charge charges cheque chq closing code cr credit credits currency customer date debit debits deposit
deposits description details dr ecs end fees for from gst holder ifsc imps inr int interest joint micr
narration neft no nominee of opening page particulars p2a p2m pos ref reference remarks rtgs savings
scheme statement summary tax the to total tran transaction transactions transfer txn type upi value
withdrawal withdrawals period current
""".split()


@lru_cache(maxsize=1)
def _vocabulary():
    words = set(_BASE_WORDS)
    for f in resources.files("hearthledger.banks").iterdir():
        if f.name.endswith(".toml"):
            data = tomllib.loads(f.read_text())
            for names in data.get("table", {}).get("columns", {}).values():
                for name in names:
                    words.update(re.findall(r"[a-z]+", name.lower()))
    return frozenset(words)


def _mask_part(part):
    if not part or _SEP.fullmatch(part):
        return part
    if part.lower() in _vocabulary():
        return part
    if any(ch.isdigit() for ch in part):
        return "".join("9" if ch.isdigit() else "X" if ch.isalpha() else ch for ch in part)
    return "X" * min(len(part), 4)


def mask_text(text):
    text = (text or "").replace("(cid:9)", " ")
    text = " ".join(text.split())
    return "".join(_mask_part(p) for p in _SEP.split(text))


def masked_layout(pages, sample_rows=4, text_lines=12):
    out = []
    for i, page in enumerate(pages, 1):
        tables = []
        for t in page.tables:
            tables.append({
                "rows": len(t),
                "width": max((len(r) for r in t), default=0),
                "sample": [[mask_text(c) if c else c for c in row] for row in t[:sample_rows]],
            })
        lines = [mask_text(l) for l in (page.text or "").splitlines() if l.strip()][:text_lines]
        out.append({"page": i, "tables": tables, "text_head": lines})
    return {"pages": out}
