"""Split a bank narration into channel, reference and counterparty using rails.toml."""

from functools import lru_cache
from importlib import resources
import re
import tomllib


@lru_cache(maxsize=1)
def _rules():
    data = tomllib.loads(resources.files("hearthledger").joinpath("rails.toml").read_text())
    return [(r["channel"], re.compile(r["pattern"], re.IGNORECASE), r.get("kinds", {})) for r in data["rule"]]


def _clean(s):
    return " ".join((s or "").split())


def parse_narration(narration):
    text = _clean(narration)
    for channel, rx, kinds in _rules():
        m = rx.search(text)
        if not m:
            continue
        g = m.groupdict()
        name = _clean(g.get("name")) or None
        sub = (g.get("sub") or "").upper()
        kind = kinds.get(sub) or kinds.get("default") if name else None
        return {"channel": channel, "reference": g.get("ref"), "counterparty": name,
                "counterparty_kind": kind}
    return {"channel": "other", "reference": None, "counterparty": None, "counterparty_kind": None}
