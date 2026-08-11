"""Outbound WATI client for salesperson lead notifications.

Salespeople have NOT messaged the bot first, so there is no open 24h
session window to use a plain session message (see
Indihomes-chatbot-V1/wati_client.py's docstring on the session window
for the contrasting case where one DOES exist). This mirrors
Indiihomes-chatbot-phase2/integrations/wati_client.py's use of the v2
sendTemplateMessage endpoint instead - same reason: v1 template sends
were unreliable/erroring for that service as of 3 Aug 2026, and v2 is
what WATI's own docs point to as current.

WATI_DRY_RUN mirrors Indihomes-chatbot-V1/crm_service.py's CRM_DRY_RUN
convention exactly: defaults true, logs the exact payload that WOULD
be sent, and returns without calling WATI. Flip WATI_DRY_RUN=false only
after reviewing logged payloads - this is the one thing in this service
whose failure mode is "message a real salesperson," so it gets the
same extra-cautious default the codebase already uses for the
equivalent CRM-write risk.
"""
import httpx

from app.config import get_settings
from app.utils.logger import get_logger
from app.utils.phone import mask_phone
from app.utils.retry import with_retry

logger = get_logger("wati_service")


def is_configured() -> bool:
    settings = get_settings()
    return bool(settings.wati_api_endpoint and settings.wati_api_key)


def is_dry_run() -> bool:
    return get_settings().wati_dry_run


def _build_parameters(property_name: str, lead_name: str, configuration: str, budget: str, possession: str) -> list[dict]:
    """WATI's expected shape for template variables: [{"name": ..., "value": ...}].

    CRITICAL: "name" must be the literal placeholder text used inside
    the approved template, not a descriptive label. The approved
    template (WATI dashboard: Templates > salesperson_lead_notification1)
    uses NUMBERED placeholders - "Property: {{1}}", "Lead: {{2}}",
    "Configuration: {{3}}", "Budget: {{4}}", "Possession: {{5}}" - not
    named ones like {{property_name}}. WATI matches "name" against the
    literal placeholder text; sending "name": "property_name" against a
    template that only has {{1}} leaves that slot unresolved, and WATI
    rejects the whole send with a 400 ("Check your template, it cannot
    have typos or blank text") rather than a helpful per-field error.

    Confirmed by direct API test against the live approved template on
    2026-08-11 - "1".."5" returns 200 and the message renders correctly
    (see claude.md, "WATI template parameter name bug", for the full
    debugging trail). Do not "clean this up" back to descriptive names
    without re-testing against a real send first - see
    scripts/send_test_notification.py.

    If the template body is ever edited to use named placeholders
    instead (e.g. {{property_name}}), these five "name" values must be
    updated to match exactly - and re-verified with a real send before
    trusting it, since a wrong name here fails SILENTLY as a generic
    400, not a clear "unknown parameter" error."""
    return [
        {"name": "1", "value": property_name or "(property)"},
        {"name": "2", "value": lead_name or "(no name)"},
        {"name": "3", "value": configuration or "-"},
        {"name": "4", "value": budget or "-"},
        {"name": "5", "value": possession or "-"},
    ]


@with_retry(attempts=3)
async def _send_template(phone: str, template_name: str, parameters: list[dict]) -> dict:
    settings = get_settings()
    base_url = f"https://{settings.wati_api_endpoint.rstrip('/')}"
    headers = {
        "Content-Type": "application/json-patch+json",
        "Authorization": settings.wati_api_key,
        # Same UA note as Indihomes-chatbot-V1/wati_client.py: without a
        # normal-looking User-Agent, Cloudflare's WAF in front of WATI
        # blocks urllib/httpx's default UA outright before it reaches
        # WATI's application layer.
        "User-Agent": "Mozilla/5.0 (compatible; IndihomesLeadRouter/1.0)",
    }
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=settings.wati_request_timeout_seconds) as client:
        resp = await client.post(
            f"/api/v2/sendTemplateMessage?whatsappNumber={phone}",
            json={"template_name": template_name, "broadcast_name": template_name, "parameters": parameters},
        )
        resp.raise_for_status()
        return resp.json()


async def send_salesperson_notification(
    phone: str,
    property_name: str,
    lead_name: str,
    configuration: str,
    budget: str,
    possession: str,
) -> dict:
    """Sends the salesperson notification template. Returns:
      {"ok": True/False, "dry_run": True/False, "provider_message_id": str|None, "error": str|None}
    Never raises - a WATI failure must produce a 'failed' notification
    entry in the response, not a 500 back to the calling chatbot."""
    settings = get_settings()
    parameters = _build_parameters(property_name, lead_name, configuration, budget, possession)

    if is_dry_run():
        # Phone masked here too (see README "Privacy / logging") - dry-run
        # logs exist to let an operator review the TEMPLATE PAYLOAD
        # (property/name/configuration/budget/possession) before going
        # live, not to confirm the exact recipient number; the number
        # itself is still what actually gets used for the real send once
        # WATI_DRY_RUN=false.
        logger.info(
            "[DRY-RUN] would send WATI template %r to %s with parameters=%s",
            settings.wati_template_name, mask_phone(phone), parameters,
        )
        return {"ok": True, "dry_run": True, "provider_message_id": None, "error": None}

    if not is_configured():
        logger.error("WATI not configured (WATI_API_ENDPOINT/WATI_API_KEY) - cannot send")
        return {"ok": False, "dry_run": False, "provider_message_id": None, "error": "wati_not_configured"}

    try:
        result = await _send_template(phone, settings.wati_template_name, parameters)
        message_id = None
        if isinstance(result, dict):
            # v2's own response shape varies by WATI account version - grab
            # whatever id-like field is present without depending on one.
            message_id = result.get("id") or result.get("messageId") or None
        return {"ok": True, "dry_run": False, "provider_message_id": message_id, "error": None}
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:300] if exc.response is not None else str(exc)
        logger.error("WATI sendTemplateMessage HTTP %s for %s: %s", exc.response.status_code if exc.response else "?", mask_phone(phone), detail)
        return {"ok": False, "dry_run": False, "provider_message_id": None, "error": f"http_{exc.response.status_code if exc.response else 'error'}: {detail}"}
    except Exception as exc:  # noqa: BLE001 - a send failure must become a recorded status, not a crash
        logger.error("WATI sendTemplateMessage failed for %s: %s", mask_phone(phone), exc)
        return {"ok": False, "dry_run": False, "provider_message_id": None, "error": str(exc)}
