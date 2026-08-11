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
    """Last 4 digits only - used both for internal logs/audit (see
    README "Privacy / logging") AND, since the Client Name/Mobile No
    template change, for the customer's masked number shown directly to
    the salesperson in the WATI message itself (Phase 3 §2). One
    convention, one function, used for both purposes deliberately - a
    salesperson only ever needs the last 4 digits to identify which
    conversation this is (they already have the customer's context from
    "Client Name"); the full number is never sent to WATI as message
    content, only ever used internally for the actual API call target
    when the RECIPIENT is a salesperson (see wati_service.py) - the
    customer's own number is never a message recipient."""
    if not digits:
        return ""
    return f"****{digits[-4:]}" if len(digits) >= 4 else "****"
