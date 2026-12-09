"""Statement dates (day-first, as Indian banks print them) to ISO 8601."""

from datetime import datetime

_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y",
    "%d-%m-%y", "%d/%m/%y",
    "%d %b %Y", "%d-%b-%Y", "%d %B %Y", "%d-%B-%Y",
    "%d %b %y", "%d-%b-%y",
)


def to_iso(text):
    """'01-11-2026' / '05 Mar 2026' / '2026-11-01' -> '2026-11-01'. Raises ValueError otherwise."""
    s = " ".join(str(text).strip().split())
    for fmt in _FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"not a date: {text!r}")
