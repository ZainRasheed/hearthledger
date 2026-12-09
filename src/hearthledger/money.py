"""Money as integer paise. Parsing bank-formatted amounts and formatting rupees."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import re

_SUFFIX = re.compile(r"\s*(dr|cr)\.?$", re.IGNORECASE)


def parse_amount(text):
    """Parse '1,23,456.78', '(500.00)', '500 Dr', '₹ 40' into signed paise. Blank or '-' -> None."""
    if text is None:
        return None
    s = str(text).strip().replace("₹", "").replace("INR", "").strip()
    if s in ("", "-"):
        return None
    sign, markers = 1, 0
    m = _SUFFIX.search(s)
    if m:
        sign, markers = (-1 if m.group(1).lower() == "dr" else 1), markers + 1
        s = s[: m.start()].strip()
    if s.startswith("(") and s.endswith(")"):
        sign, markers, s = -1, markers + 1, s[1:-1].strip()
    if s.startswith(("-", "+")):
        markers += 1
    if markers > 1:
        raise ValueError(f"ambiguous sign: {text!r}")
    s = s.replace(",", "").replace(" ", "")
    try:
        value = Decimal(s)
    except InvalidOperation as e:
        raise ValueError(f"not an amount: {text!r}") from e
    if not value.is_finite():
        raise ValueError(f"not an amount: {text!r}")
    paise = (value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return sign * int(paise)


def _group_indian(digits):
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def format_inr(paise):
    """12345678 -> '₹1,23,456.78'; negatives use a minus sign."""
    sign = "−" if paise < 0 else ""
    rupees, p = divmod(abs(paise), 100)
    return f"{sign}₹{_group_indian(str(rupees))}.{p:02d}"
