"""Generic statement parser driven by a bank Profile (docs/lld.md §3).

Input is a list of Pages (text + tables, as a PDF library extracts them). Output is a
ParsedStatement whose rows have already been checked against the running balance.
"""

from dataclasses import dataclass, field
import re

from .banks import _norm
from .dates import to_iso
from .money import parse_amount
from .rails import parse_narration

_AMOUNT_TOKEN = re.compile(r"-?[\d,]+\.\d{2}(?:\s*(?:cr|dr)\.?)?", re.IGNORECASE)


@dataclass
class Page:
    text: str
    tables: list


@dataclass
class ParsedStatement:
    rows: list
    period_from: str | None = None
    period_to: str | None = None
    opening_minor: int | None = None
    closing_minor: int | None = None
    warnings: list = field(default_factory=list)


class ParseError(Exception):
    """kind is 'parse_failed' (layout not understood) or 'unbalanced' (numbers don't add up)."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def _cell(c):
    return " ".join((c or "").replace("(cid:9)", " ").split())


def _row_text(row):
    return " ".join(_cell(c) for c in row if c)


def _balance_row_amount(row):
    # Cells are joined without spaces: a long "Opening Balance 1,000.00" can be cut at a cell border.
    found = _AMOUNT_TOKEN.findall("".join(_cell(c) for c in row if c))
    return parse_amount(found[-1]) if found else None


def _match_header(row, profile):
    """Return {field: column index} if this row is the table header, else None."""
    mapping = {}
    for idx, cell in enumerate(row):
        n = _norm(cell)
        if not n:
            continue
        for fld, names in profile.columns.items():
            if fld not in mapping and any(n == s or n.startswith(s + " ") for s in names):
                mapping[fld] = idx
                break
    needed = {"date", "narration", "balance"} | ({"debit", "credit"} if profile.amount_style == "split" else {"amount"})
    return mapping if needed <= mapping.keys() else None


def _is_date(text):
    try:
        to_iso(text)
        return True
    except ValueError:
        return False


def _amount(row, cols, profile):
    get = lambda f: _cell(row[cols[f]]) if f in cols and cols[f] < len(row) else ""
    if profile.amount_style == "split":
        dr, cr = parse_amount(get("debit")), parse_amount(get("credit"))
        if dr is not None and cr is not None and dr and cr:
            raise ParseError("parse_failed", f"row has both debit and credit: {_row_text(row)[:60]}")
        if dr:
            return -abs(dr)
        if cr:
            return abs(cr)
        return None
    amt = parse_amount(get("amount"))
    if amt is None:
        return None
    flag = get("drcr").lower().rstrip(".")
    if flag in ("dr", "d", "debit"):
        return -abs(amt)
    if flag in ("cr", "c", "credit"):
        return abs(amt)
    return amt


def parse_pages(pages, profile):
    text = "\n".join((p.text or "").replace("(cid:9)", " ") for p in pages)
    st = ParsedStatement(rows=[])
    if profile.period_regex:
        m = re.search(profile.period_regex, text, re.IGNORECASE)
        if m:
            st.period_from, st.period_to = to_iso(m.group("from")), to_iso(m.group("to"))

    cols, header_width, done = None, None, False
    opening_rx = re.compile(profile.opening_row, re.I) if profile.opening_row else None
    closing_rx = re.compile(profile.closing_row, re.I) if profile.closing_row else None
    skip_rx = [re.compile(s, re.I) for s in profile.skip_rows]
    for page in pages:
        for table in page.tables:
            if done:
                break
            width = max((len(r) for r in table), default=0)
            # A table without its own header continues the last one only if it is as wide.
            in_table = cols is not None and width == header_width
            for row in table:
                header = _match_header(row, profile)
                if header:
                    cols, header_width, in_table = header, width, True
                    continue
                if not in_table:
                    continue
                active = cols
                joined = _row_text(row)
                if not joined:
                    continue
                if opening_rx and opening_rx.search(joined):
                    st.opening_minor = _balance_row_amount(row)
                    continue
                if closing_rx and closing_rx.search(joined):
                    st.closing_minor = _balance_row_amount(row)
                    done = True
                    break
                if any(rx.search(joined) for rx in skip_rx):
                    continue
                date_cell = _cell(row[active["date"]]) if active["date"] < len(row) else ""
                narration = _cell(row[active["narration"]]) if active["narration"] < len(row) else ""
                amount = _amount(row, active, profile)
                if not _is_date(date_cell):
                    if st.rows and narration and amount is None:
                        st.rows[-1]["narration"] = f"{st.rows[-1]['narration']} {narration}".strip()
                    continue
                if amount is None:
                    st.warnings.append(f"skipped row without amount: {date_cell}")
                    continue
                ref_cell = _cell(row[active["reference"]]) if "reference" in active and active["reference"] < len(row) else ""
                st.rows.append({
                    "tx_date": to_iso(date_cell),
                    "amount_minor": amount,
                    "balance_minor": parse_amount(_cell(row[active["balance"]])) if active["balance"] < len(row) else None,
                    "narration": narration,
                    "reference": ref_cell or None,
                })
        if done:
            break

    if cols is None:
        raise ParseError("parse_failed", f"no transaction table header found for {profile.name}")
    if not st.rows:
        raise ParseError("parse_failed", "no transactions found")
    for r in st.rows:
        rail = parse_narration(r["narration"])
        r.update(channel=rail["channel"], counterparty=rail["counterparty"],
                 counterparty_kind=rail["counterparty_kind"])
        r["reference"] = rail["reference"] or r["reference"]
    _validate(st)
    return st


def _validate(st):
    first = st.rows[0]
    prev = st.opening_minor
    if prev is None and first["balance_minor"] is not None:
        prev = st.opening_minor = first["balance_minor"] - first["amount_minor"]
        st.warnings.append("opening balance derived from the first row")
    for i, r in enumerate(st.rows, 1):
        if r["balance_minor"] is None or prev is None:
            prev = None if r["balance_minor"] is None else r["balance_minor"]
            continue
        if prev + r["amount_minor"] != r["balance_minor"]:
            raise ParseError("unbalanced", f"row {i} ({r['tx_date']}): expected balance "
                                           f"{(prev + r['amount_minor']) / 100:.2f}, statement says "
                                           f"{r['balance_minor'] / 100:.2f}")
        prev = r["balance_minor"]
    if st.closing_minor is not None:
        total = st.opening_minor + sum(r["amount_minor"] for r in st.rows) if st.opening_minor is not None else None
        if total is not None and total != st.closing_minor:
            raise ParseError("unbalanced", f"opening + rows = {total / 100:.2f}, closing balance says "
                                           f"{st.closing_minor / 100:.2f}")
