"""Phone normalization - same rule as Indiihomes-chatbot-phase2/utils/helpers.py
normalize_phone(), duplicated deliberately rather than imported (this
service does not depend on either chatbot repo, and it's four lines)."""
import re


def normalize_phone(raw: str) -> str:
    """Strip everything but digits and ensure a country-code prefix.
    Defaults to +91 (India), since every phone in this pipeline -
    customer or salesperson - is Indian. Returns "" for empty/garbage
    input rather than raising, so a bad salesperson phone degrades to
    'needs_assignment' instead of crashing the whole request."""
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 10:
        digits = "91" + digits
    return digits


def is_valid_phone(digits: str) -> bool:
    """A normalized Indian mobile number: country code 91 + a 10-digit
    number starting 6-9. Anything else is treated as missing/invalid so
    the caller marks that assignment 'needs_assignment' rather than
    firing a WATI call at a malformed number."""
    return bool(re.fullmatch(r"91[6-9]\d{9}", digits or ""))


def mask_phone(digits: str) -> str:
    """Last 4 digits only, for logs - see README "Privacy / logging"."""
    if not digits:
        return ""
    return f"...{digits[-4:]}" if len(digits) >= 4 else "...."
