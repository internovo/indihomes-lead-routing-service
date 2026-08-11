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


def _build_parameters(client_name: str, client_mobile_masked: str, configuration: str, budget: str) -> list[dict]:
    """WATI's expected shape for template variables: [{"name": ..., "value": ...}].

    CRITICAL: "name" must be the literal placeholder text used inside
    the approved template, not a descriptive label - see the 2026-08-11
    incident in claude.md, "WATI template parameter name bug", for why
    this burned a real send earlier. This template
    (salesperson_lead_notification2) uses NUMBERED placeholders
    {{1}}..{{4}} - "Client Name: {{1}}", "Mobile No: {{2}}",
    "Looking For: {{3}}", "Budget: {{4}}" - so "name" here is "1"."4",
    matching that convention exactly. Re-verify with a real send
    (scripts/send_test_notification.py) any time this changes.

    Only 4 variables now, not 5 - the CP Name/CP Firm Name/CP
    Location/CP Number/Remarks block, and the property name, are NOT
    sent as variables. The CP block is literal static text baked into
    the approved template body itself (Phase 3 product decision,
    2026-08-11 - "this field remains the exact same"). Property name is
    deliberately omitted per the same instruction's explicit 4-field
    list, though a salesperson handling multiple properties won't be
    able to tell which listing this is about from the message alone -
    see claude.md if this needs revisiting.

    client_mobile_masked must already be masked (see app/utils/phone.py
    mask_phone()) before being passed in here - this function does not
    mask on your behalf, same privacy discipline as everywhere else in
    this service (see lead_router.py's own docstring on this)."""
    return [
        {"name": "1", "value": client_name or "(no name)"},
        {"name": "2", "value": client_mobile_masked or "-"},
        {"name": "3", "value": configuration or "-"},
        {"name": "4", "value": budget or "-"},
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
    client_name: str,
    client_phone_raw: str,
    configuration: str,
    budget: str,
) -> dict:
    """Sends the salesperson notification template. Returns:
      {"ok": True/False, "dry_run": True/False, "provider_message_id": str|None, "error": str|None}
    Never raises - a WATI failure must produce a 'failed' notification
    entry in the response, not a 500 back to the calling chatbot.

    `phone` is the RECIPIENT (the salesperson's number - the actual
    WATI API call target). `client_phone_raw` is the CUSTOMER's number,
    unmasked, passed through so this function can mask it consistently
    right at the point of use (see app/utils/phone.py mask_phone()) -
    never pass an already-masked value in here, and never log
    `client_phone_raw` itself anywhere in this function."""
    settings = get_settings()
    client_mobile_masked = mask_phone(client_phone_raw)
    parameters = _build_parameters(client_name, client_mobile_masked, configuration, budget)

    if is_dry_run():
        # Recipient phone masked here too (see README "Privacy / logging") -
        # dry-run logs exist to let an operator review the TEMPLATE
        # PAYLOAD before going live, not to confirm the exact recipient
        # number. Note parameters already contains the masked client
        # number (client_mobile_masked) as intended message content, not
        # as something being hidden from this log line - that value is
        # SUPPOSED to be masked in the actual WhatsApp message too.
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
