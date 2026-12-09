"""Keep identifiers out of the database: masked account numbers, salted handle hashes."""

import hashlib


def mask_account(number):
    """Return only the last 4 digits of an account number (any formatting)."""
    digits = "".join(ch for ch in str(number) if ch.isdigit())
    if len(digits) < 4:
        raise ValueError("need at least 4 digits")
    return digits[-4:]


def hash_handle(handle, salt):
    """Salted SHA-256 of a UPI handle (or similar), case/space-insensitive."""
    norm = str(handle).strip().lower()
    return hashlib.sha256(f"{salt}\x00{norm}".encode()).hexdigest()
