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
    account_last4: str | None = None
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


def _amount(row, cols, profile, where):
    get = lambda f: _cell(row[cols[f]]) if f in cols and cols[f] < len(row) else ""
    try:
        if profile.amount_style == "split":
            dr, cr = parse_amount(get("debit")), parse_amount(get("credit"))
            if dr and cr:
                raise ParseError("parse_failed", f"{where} has both a debit and a credit")
            if dr:
                return -abs(dr)
            if cr:
                return abs(cr)
            return None
        amt = parse_amount(get("amount"))
    except ValueError:
        raise ParseError("parse_failed", f"{where}: amount cell is not a single amount") from None
    if amt is None:
        return None
    flag = get("drcr").lower().rstrip(".")
    if flag in ("dr", "d", "debit"):
        return -abs(amt)
    if flag in ("cr", "c", "credit"):
        return abs(amt)
    return amt


def _get(row, cols, fld):
    idx = cols.get(fld)
    return _cell(row[idx]) if idx is not None and idx < len(row) else ""


def _has_dated_row(table):
    return any(row and _is_date(_cell(row[0])) for row in table)


def parse_pages(pages, profile):
    """Messages in ParseError name row numbers and dates only: never narration or amounts."""
    text = "\n".join((p.text or "").replace("(cid:9)", " ") for p in pages)
    st = ParsedStatement(rows=[])
    if profile.period_regex:
        m = re.search(profile.period_regex, text, re.IGNORECASE)
        if m:
            try:
                st.period_from, st.period_to = to_iso(m.group("from")), to_iso(m.group("to"))
            except ValueError:
                raise ParseError("parse_failed", "statement period is not a readable date range") from None
    if profile.account_regex:
        m = re.search(profile.account_regex, text, re.IGNORECASE)
        tail = m.group("number")[-4:] if m else ""
        st.account_last4 = tail if tail.isdigit() else None

    cols, header_width, done = None, None, False
    opening_seen = closing_seen = False
    opening_rx = re.compile(profile.opening_row, re.I) if profile.opening_row else None
    closing_rx = re.compile(profile.closing_row, re.I) if profile.closing_row else None
    skip_rx = [re.compile(s, re.I) for s in profile.skip_rows]
    for page_no, page in enumerate(pages, 1):
        for table in page.tables:
            if done:
                break
            width = max((len(r) for r in table), default=0)
            # A table without its own header continues the last one only if it is as wide.
            in_table = cols is not None and width == header_width
            if cols is not None and not in_table and not any(_match_header(r, profile) for r in table) \
                    and _has_dated_row(table):
                raise ParseError("parse_failed", f"page {page_no} has a {width}-column table with dated rows "
                                                 f"that doesn't match the {header_width}-column transaction table")
            for row in table:
                header = _match_header(row, profile)
                if header:
                    cols, header_width, in_table = header, width, True
                    continue
                if not in_table:
                    continue
                joined = _row_text(row)
                if not joined:
                    continue
                try:
                    if opening_rx and opening_rx.search(joined):
                        st.opening_minor, opening_seen = _balance_row_amount(row), True
                        continue
                    if closing_rx and closing_rx.search(joined):
                        st.closing_minor, closing_seen, done = _balance_row_amount(row), True, True
                        break
                except ValueError:
                    raise ParseError("parse_failed", "opening or closing balance is not readable") from None
                if any(rx.search(joined) for rx in skip_rx):
                    continue
                date_cell = _get(row, cols, "date")
                narration = _get(row, cols, "narration")
                is_dated = _is_date(date_cell)
                n = len(st.rows)
                where = f"row {n + 1} ({to_iso(date_cell)})" if is_dated else f"the line after row {n}"
                amount = _amount(row, cols, profile, where)
                if not is_dated:
                    if st.rows and narration and amount is None:
                        st.rows[-1]["narration"] = f"{st.rows[-1]['narration']} {narration}".strip()
                        continue
                    if amount is not None:
                        raise ParseError("parse_failed", f"{where} has an amount but no readable date")
                    continue
                if amount is None:
                    raise ParseError("parse_failed", f"{where} has a date but no amount")
                try:
                    balance = parse_amount(_get(row, cols, "balance"))
                except ValueError:
                    raise ParseError("parse_failed", f"{where}: balance cell is not a single amount") from None
                st.rows.append({
                    "tx_date": to_iso(date_cell),
                    "amount_minor": amount,
                    "balance_minor": balance,
                    "narration": narration,
                    "reference": _get(row, cols, "reference") or None,
                })
        if done:
            break

    if cols is None:
        raise ParseError("parse_failed", f"no transaction table header found for {profile.name}")
    if opening_rx and not opening_seen:
        raise ParseError("parse_failed", "opening balance row not found (check table.opening_row)")
    if closing_rx and not closing_seen:
        raise ParseError("parse_failed", "closing balance row not found (check table.closing_row); "
                                         "rows may be missing")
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
    """Running balance from the opening balance; a row without a printed balance doesn't reset it."""
    first = st.rows[0]
    if st.opening_minor is None:
        if first["balance_minor"] is None:
            raise ParseError("parse_failed", "no opening balance and the first row has no balance")
        st.opening_minor = first["balance_minor"] - first["amount_minor"]
        st.warnings.append("opening balance derived from the first row")
    expected = st.opening_minor
    for i, r in enumerate(st.rows, 1):
        expected += r["amount_minor"]
        if r["balance_minor"] is not None and r["balance_minor"] != expected:
            raise ParseError("unbalanced", f"row {i} ({r['tx_date']}): balance doesn't follow from the "
                                           "previous balance and this row's amount")
    if st.closing_minor is not None and expected != st.closing_minor:
        raise ParseError("unbalanced", "opening balance plus all rows doesn't equal the closing balance; "
                                       "rows may be missing or misread")
