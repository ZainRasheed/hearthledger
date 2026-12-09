"""Bank profiles: one TOML file per bank describes its statement layout (docs/lld.md §3).

Adding a bank means adding <bank_id>.toml (here, or in ~/.hearthledger/banks/ while it's being
tried out). The parser itself does not change.
"""

from dataclasses import dataclass, field
from importlib import resources
import os
import re
import tomllib

REQUIRED_COLUMNS = ("date", "narration", "balance")


@dataclass
class Profile:
    bank_id: str
    name: str
    columns: dict
    amount_style: str = "split"
    detect_text: list = field(default_factory=list)
    period_regex: str | None = None
    opening_row: str | None = None
    closing_row: str | None = None
    skip_rows: list = field(default_factory=list)
    password_ref: str | None = None
    account_regex: str | None = None
    email_senders: list = field(default_factory=list)
    email_subject_regex: str | None = None
    email_subject_search: str | None = None

    @classmethod
    def from_dict(cls, d):
        table = d.get("table", {})
        cols = {k: [_norm(s) for s in v] for k, v in table.get("columns", {}).items()}
        missing = [c for c in REQUIRED_COLUMNS if c not in cols]
        style = table.get("amount_style", "split")
        if style == "split":
            missing += [c for c in ("debit", "credit") if c not in cols]
        elif style == "signed":
            missing += [] if "amount" in cols else ["amount"]
        else:
            raise ValueError(f"{d.get('bank_id')}: amount_style must be 'split' or 'signed'")
        if missing:
            raise ValueError(f"{d.get('bank_id')}: profile is missing columns {missing}")
        return cls(bank_id=d["bank_id"], name=d["name"], columns=cols, amount_style=style,
                   detect_text=[t.lower() for t in d.get("detect", {}).get("any_text", [])],
                   period_regex=d.get("period", {}).get("regex"),
                   opening_row=table.get("opening_row"), closing_row=table.get("closing_row"),
                   skip_rows=table.get("skip_rows", []), password_ref=d.get("password_ref"),
                   account_regex=d.get("account", {}).get("regex"),
                   email_senders=[x.lower() for x in d.get("email", {}).get("sender_domains", [])],
                   email_subject_regex=d.get("email", {}).get("subject_regex"),
                   email_subject_search=d.get("email", {}).get("subject_search"))

    def detects(self, text):
        low = (text or "").lower()
        return any(t in low for t in self.detect_text)


def _norm(s):
    s = (s or "").replace("(cid:9)", " ").lower()
    s = re.sub(r"[^\w/ ]", " ", s)
    return " ".join(s.split())


def _candidates(bank_id, extra_dirs):
    for d in extra_dirs or []:
        yield os.path.join(d, f"{bank_id}.toml")
    yield resources.files("hearthledger.banks").joinpath(f"{bank_id}.toml")


def load_profile(bank_id, extra_dirs=None):
    if not re.fullmatch(r"[a-z0-9_]+", bank_id or ""):
        raise KeyError(bank_id)
    for path in _candidates(bank_id, extra_dirs):
        try:
            with open(path, "rb") as f:
                return Profile.from_dict(tomllib.load(f))
        except FileNotFoundError:
            continue
    raise KeyError(f"no profile for bank {bank_id!r}")
