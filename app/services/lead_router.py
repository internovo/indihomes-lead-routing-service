"""Orchestrator for POST /save-and-route: idempotency -> Cosmos resolve
-> per-project WATI send -> durable log. This is the single place all
the plan's rules (section 10, "Idempotency, Retries, and Failure
Handling") live, mirroring how Indiihomes-chatbot-phase2/services/
campaign_service.py centralizes ITS hard rules in one orchestrator
function rather than spreading them across callers.

Idempotency (see app/repositories/routing_log.py for the full design):
this function calls claim_or_get() exactly once. Depending on the
outcome it either does the real work (resolve + send) or, for a
request that lost a genuine concurrency race, does NOTHING but read
back what the winner has recorded so far - that is what guarantees a
concurrent duplicate request can never cause a duplicate WATI send.

Privacy: sales_person_number is masked (see app/utils/phone.py
mask_phone()) everywhere this function writes or returns data - the
persisted Cosmos/local record AND the API response body. The response
is masked too, not just storage, because both chatbot callers log
response bodies on non-2xx/207 outcomes (see lead_routing_client.py in
each repo) - an unmasked API response would leak the full number into
THEIR logs even if this service's own logs were clean. The one place
the FULL number is ever used is the outbound WATI request itself
(wati_service.send_salesperson_notification), which is not a log.
"""
import uuid

from app.repositories import routing_log
from app.repositories.routing_log import ConfigurationError
from app.schemas.leads import NotificationResult, SaveAndRouteRequest, SaveAndRouteResponse
from app.config import get_settings
from app.services import cosmos_projects, propog_projects, wati_service
from app.utils.idempotency import build_key
from app.utils.logger import get_logger
from app.utils.phone import mask_phone, normalize_phone

logger = get_logger("lead_router")


def _project_resolver():
    """PROJECT_SOURCE picks the module, read per call (tests switch it)."""
    return propog_projects if get_settings().project_source == "propog" else cosmos_projects


async def route_lead(req: SaveAndRouteRequest, idempotency_header: str | None) -> tuple[SaveAndRouteResponse, int]:
    """Returns (response, http_status). http_status follows the plan's
    section 5 table: 200 all-sent, 207 partial success (some
    not_found/needs_assignment/failed alongside at least one sent, or
    all resolved-but-none-sendable), 404 when NO project code resolves
    at all, 400 for no project codes on the request."""
    phone = normalize_phone(req.phone)
    project_codes = req.all_project_codes()

    if not project_codes:
        # Validation failure - caller (route) turns this into HTTP 400.
        raise ValueError("project_codes must contain at least one project code")

    idempotency_key = build_key(
        idempotency_header, req.source, phone, req.outcome or "", project_codes, req.source_lead_id,
    )

    new_lead_id = str(uuid.uuid4())
    claim_skeleton = {
        "leadId": new_lead_id,
        "source": req.source,
        "leadPhoneLast4": mask_phone(phone),
        "projectCodes": project_codes,
        "outcome": req.outcome,
        "notifications": [],
    }

    try:
        owned, doc = await routing_log.claim_or_get(idempotency_key, claim_skeleton)
    except ConfigurationError as exc:
        # Cosmos IS configured but unreachable - a real production
        # misconfiguration. Fail loudly and clearly rather than silently
        # degrading to the non-authoritative local file, which could
        # let two replicas both think they own the same key.
        logger.error("Idempotency store unavailable for key %s: %s", idempotency_key, exc)
        raise

    lead_id = doc.get("leadId", new_lead_id)

    if not owned and doc.get("status") == "processing":
        # A genuinely concurrent request currently owns this key.
        # Per the module's contract, we do NOT resolve projects or call
        # WATI here - just report back whatever the owner has recorded
        # so far (which may be nothing yet for some codes).
        notifications = _notifications_from_prior(doc, project_codes)
        http_status = _status_for(notifications)
        logger.info(
            "save-and-route lead_id=%s source=%s: concurrent request already owns idempotency "
            "key %s (status=processing) - not sending anything from this call",
            lead_id, req.source, idempotency_key,
        )
        return SaveAndRouteResponse(success=http_status != 404, lead_id=lead_id, notifications=notifications), http_status

    # Either we freshly claimed the key (owned=True), or this is a
    # genuine, non-concurrent repeat call for an already-"complete" key
    # (owned=False) - both cases do real work, retrying only whatever
    # wasn't already sent.
    already_sent_codes = {
        n["projectCode"] for n in doc.get("notifications", []) if n.get("status") == "sent"
    }
    if already_sent_codes:
        logger.info(
            "Idempotency key %s seen before (lead_id=%s) - %d of %d project(s) already sent, "
            "re-attempting the rest only",
            idempotency_key, lead_id, len(already_sent_codes), len(project_codes),
        )

    resolved = {}
    try:
        # Only resolve codes NOT already recorded as sent - avoids a
        # pointless Cosmos round trip for a pure repeat call where
        # everything already succeeded, and (more importantly) means a
        # Cosmos outage on a retry attempt can never re-jeopardize a
        # project that was already successfully notified.
        codes_to_resolve = [c for c in project_codes if c not in already_sent_codes]
        if codes_to_resolve:
            resolved = await _project_resolver().resolve_projects(codes_to_resolve)
    except Exception as exc:  # noqa: BLE001 - a Cosmos outage must degrade to a clean
        # per-code "failed" result (still recorded, still retryable on
        # the next call), never an unhandled 500 that also discards
        # whatever already succeeded in already_sent_codes.
        logger.error("Project lookup (%s) failed while resolving %s: %s", get_settings().project_source, project_codes, exc)
        project_lookup_error = str(exc)
    else:
        project_lookup_error = None

    notifications: list[NotificationResult] = []
    persisted_notifications: list[dict] = []

    for code in project_codes:
        project = resolved.get(code)

        if code in already_sent_codes:
            prior = next(
                (n for n in doc.get("notifications", []) if n.get("projectCode") == code),
                {},
            )
            result = NotificationResult(
                project_code=code,
                property_name=prior.get("propertyName", ""),
                sales_person=prior.get("salesPerson", ""),
                sales_person_number=prior.get("salesPersonNumberMasked", ""),
                status="sent",
                wati_message_id=prior.get("watiMessageId"),
            )
            notifications.append(result)
            persisted_notifications.append(_persisted_entry(result))
            continue

        if project_lookup_error is not None:
            # Was "cosmos_lookup_failed:" before propOG became a source. Old
            # routing-log entries keep that text; nothing parses it, and the
            # status ("failed") is what retries key on.
            result = NotificationResult(project_code=code, status="failed", error=f"project_lookup_failed: {project_lookup_error}")
            notifications.append(result)
            persisted_notifications.append(_persisted_entry(result))
            continue

        if project is None or not project.found:
            result = NotificationResult(project_code=code, status="not_found")
            notifications.append(result)
            persisted_notifications.append(_persisted_entry(result))
            continue

        if project.needs_assignment:
            result = NotificationResult(
                project_code=code,
                property_name=project.property_name,
                sales_person=project.sales_person,
                sales_person_number=mask_phone(project.sales_person_number),
                status="needs_assignment",
            )
            notifications.append(result)
            persisted_notifications.append(_persisted_entry(result))
            continue

        # This is the ONLY place the full, unmasked salesperson number
        # is ever used - passed straight to the WATI client for the
        # actual send, never assigned to a variable that gets logged or
        # persisted. `phone` (the CUSTOMER's own number, also unmasked
        # here) is passed through too - wati_service masks it internally
        # right before building the message content (Client Name/Mobile
        # No template change, 2026-08-11) - never mask it here first, or
        # wati_service would double-mask an already-masked string.
        send_result = await wati_service.send_salesperson_notification(
            phone=project.sales_person_number,
            client_name=req.name or "",
            client_phone_raw=phone,
            configuration=req.configuration or "",
            budget=req.budget or "",
        )

        if send_result["ok"]:
            result = NotificationResult(
                project_code=code,
                property_name=project.property_name,
                sales_person=project.sales_person,
                sales_person_number=mask_phone(project.sales_person_number),
                status="sent",
                wati_message_id=send_result.get("provider_message_id"),
            )
        else:
            result = NotificationResult(
                project_code=code,
                property_name=project.property_name,
                sales_person=project.sales_person,
                sales_person_number=mask_phone(project.sales_person_number),
                status="failed",
                error=send_result.get("error"),
            )
        notifications.append(result)
        persisted_notifications.append(_persisted_entry(result))

    final_doc = {
        "leadId": lead_id,
        "source": req.source,
        "leadPhoneLast4": mask_phone(phone),
        "projectCodes": project_codes,
        "outcome": req.outcome,
        "notifications": persisted_notifications,
        "status": "complete",
    }
    if doc.get("_etag"):
        final_doc["_etag"] = doc["_etag"]

    await routing_log.finalize(idempotency_key, final_doc)

    http_status = _status_for(notifications)

    logger.info(
        "save-and-route lead_id=%s phone=%s source=%s statuses=%s",
        lead_id, mask_phone(phone), req.source, {n.project_code: n.status for n in notifications},
    )

    response = SaveAndRouteResponse(success=http_status != 404, lead_id=lead_id, notifications=notifications)
    return response, http_status


def _persisted_entry(result: NotificationResult) -> dict:
    """Notification dict as written to the idempotency/audit store.
    sales_person_number is ALREADY masked on `result` by the time this
    is called (see route_lead above) - this function does not mask
    anything itself, it just renames the field to make that explicit at
    the storage layer too, so a future reader of the JSON can't
    mistake it for the real number."""
    return {
        "projectCode": result.project_code,
        "propertyName": result.property_name,
        "salesPerson": result.sales_person,
        "salesPersonNumberMasked": result.sales_person_number,
        "status": result.status,
        "watiMessageId": result.wati_message_id,
        "error": result.error,
    }


def _notifications_from_prior(doc: dict, project_codes: list[str]) -> list[NotificationResult]:
    """Builds a response purely from an existing doc, for the
    concurrent-request-in-progress case - no Cosmos project resolution,
    no WATI calls. Codes the owner hasn't recorded yet are reported as
    'processing' so the caller can tell them apart from a genuine
    failure and knows to retry the SAME idempotency key shortly."""
    by_code = {n.get("projectCode"): n for n in doc.get("notifications", [])}
    out = []
    for code in project_codes:
        prior = by_code.get(code)
        if prior is None:
            out.append(NotificationResult(project_code=code, status="processing"))
            continue
        out.append(NotificationResult(
            project_code=code,
            property_name=prior.get("propertyName", ""),
            sales_person=prior.get("salesPerson", ""),
            sales_person_number=prior.get("salesPersonNumberMasked", ""),
            status=prior.get("status", "processing"),
            wati_message_id=prior.get("watiMessageId"),
            error=prior.get("error"),
        ))
    return out


def _status_for(notifications: list[NotificationResult]) -> int:
    status_set = {n.status for n in notifications}
    if status_set == {"not_found"}:
        return 404
    if status_set == {"sent"}:
        return 200
    return 207
