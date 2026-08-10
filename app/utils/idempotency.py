"""Builds the idempotency key a routing request is stored/looked-up under.

Prefers the caller-supplied X-Idempotency-Key header (which itself
should be `<source>:<source_lead_id>` per the shared contract - see
Indihomes_WATI_Salesperson_Routing_Implementation_Plan.docx section 5).
Falls back to a deterministic hash of (source, phone, outcome, sorted
project codes) when the header is missing, so a caller that forgets
the header still gets duplicate-suppression rather than silently
sending the same salesperson two messages for a retried webhook."""
import hashlib


def build_key(
    header_value: str | None,
    source: str,
    phone: str,
    outcome: str,
    project_codes: list[str],
    source_lead_id: str | None = None,
) -> str:
    if header_value and header_value.strip():
        return header_value.strip()

    if source_lead_id:
        return f"{source}:{source_lead_id}"

    basis = "|".join([
        source or "",
        phone or "",
        outcome or "",
        ",".join(sorted(project_codes or [])),
    ])
    digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]
    return f"{source}:hash:{digest}"
