import asyncio
import json

import pytest

from app.repositories import routing_log
from app.schemas.leads import SaveAndRouteRequest
from app.services import cosmos_projects, lead_router
from app.services.cosmos_projects import ResolvedProject


@pytest.fixture(autouse=True)
def _isolate_routing_log(tmp_path, monkeypatch):
    monkeypatch.setattr(routing_log, "_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(routing_log, "_LOG_PATH", str(tmp_path / "routing_log.json"))
    monkeypatch.setattr(routing_log, "_local_locks", {})
    yield


@pytest.mark.asyncio
async def test_single_valid_project_sent_returns_200(monkeypatch):
    async def fake_resolve(codes):
        return {"INV_GW_552": ResolvedProject(
            code="INV_GW_552", found=True, property_name="38 Avenue",
            sales_person="Krutika", sales_person_number="919769235443",
        )}

    async def fake_send(**kwargs):
        return {"ok": True, "dry_run": True, "provider_message_id": None, "error": None}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)
    monkeypatch.setattr(lead_router.wati_service, "send_salesperson_notification", fake_send)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552"])
    response, http_status = await lead_router.route_lead(req, "direct_website:lead-1")

    assert http_status == 200
    assert response.success is True
    assert response.notifications[0].status == "sent"
    assert response.notifications[0].sales_person == "Krutika"


@pytest.mark.asyncio
async def test_multiple_projects_different_salespeople_never_reuses_salesperson(monkeypatch):
    async def fake_resolve(codes):
        return {
            "INV_GW_552": ResolvedProject(
                code="INV_GW_552", found=True, property_name="38 Avenue",
                sales_person="Krutika", sales_person_number="919769235443",
            ),
            "INV_KDE_608": ResolvedProject(
                code="INV_KDE_608", found=True, property_name="Kandivali Heights",
                sales_person="Arpit", sales_person_number="919876500000",
            ),
        }

    sent_to = []

    async def fake_send(phone, property_name, **kwargs):
        sent_to.append((phone, property_name))
        return {"ok": True, "dry_run": True, "provider_message_id": None, "error": None}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)
    monkeypatch.setattr(lead_router.wati_service, "send_salesperson_notification", fake_send)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552", "INV_KDE_608"])
    response, http_status = await lead_router.route_lead(req, None)

    assert http_status == 200
    by_code = {n.project_code: n for n in response.notifications}
    assert by_code["INV_GW_552"].sales_person == "Krutika"
    assert by_code["INV_KDE_608"].sales_person == "Arpit"
    # Each project's salesperson got exactly their own project's phone -
    # no cross-contamination / reuse of the first salesperson.
    assert sent_to == [
        ("919769235443", "38 Avenue"),
        ("919876500000", "Kandivali Heights"),
    ]


@pytest.mark.asyncio
async def test_unknown_project_returns_404_when_its_the_only_code(monkeypatch):
    async def fake_resolve(codes):
        return {"INV_UNKNOWN": ResolvedProject(code="INV_UNKNOWN", found=False, reason="not_found")}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_UNKNOWN"])
    response, http_status = await lead_router.route_lead(req, None)

    assert http_status == 404
    assert response.success is False
    assert response.notifications[0].status == "not_found"


@pytest.mark.asyncio
async def test_partial_success_returns_207(monkeypatch):
    async def fake_resolve(codes):
        return {
            "INV_GW_552": ResolvedProject(
                code="INV_GW_552", found=True, property_name="38 Avenue",
                sales_person="Krutika", sales_person_number="919769235443",
            ),
            "INV_UNKNOWN": ResolvedProject(code="INV_UNKNOWN", found=False, reason="not_found"),
        }

    async def fake_send(**kwargs):
        return {"ok": True, "dry_run": True, "provider_message_id": None, "error": None}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)
    monkeypatch.setattr(lead_router.wati_service, "send_salesperson_notification", fake_send)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552", "INV_UNKNOWN"])
    response, http_status = await lead_router.route_lead(req, None)

    assert http_status == 207
    statuses = {n.project_code: n.status for n in response.notifications}
    assert statuses == {"INV_GW_552": "sent", "INV_UNKNOWN": "not_found"}


@pytest.mark.asyncio
async def test_missing_salesperson_assignment_needs_assignment_no_wati_call(monkeypatch):
    async def fake_resolve(codes):
        return {"INV_GW_552": ResolvedProject(
            code="INV_GW_552", found=True, property_name="38 Avenue",
            sales_person="", sales_person_number="", needs_assignment=True, reason="needs_assignment",
        )}

    called = {"n": 0}

    async def fake_send(**kwargs):
        called["n"] += 1
        return {"ok": True, "dry_run": True, "provider_message_id": None, "error": None}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)
    monkeypatch.setattr(lead_router.wati_service, "send_salesperson_notification", fake_send)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552"])
    response, http_status = await lead_router.route_lead(req, None)

    assert called["n"] == 0
    assert response.notifications[0].status == "needs_assignment"
    assert http_status == 207


@pytest.mark.asyncio
async def test_invalid_salesperson_number_needs_assignment(monkeypatch):
    """Resolved project HAS a name but the number failed phone
    validation upstream in cosmos_projects - same needs_assignment path,
    no WATI call."""
    async def fake_resolve(codes):
        return {"INV_GW_552": ResolvedProject(
            code="INV_GW_552", found=True, property_name="38 Avenue",
            sales_person="Krutika", sales_person_number="12345",
            needs_assignment=True, reason="needs_assignment",
        )}

    called = {"n": 0}

    async def fake_send(**kwargs):
        called["n"] += 1

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)
    monkeypatch.setattr(lead_router.wati_service, "send_salesperson_notification", fake_send)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552"])
    response, http_status = await lead_router.route_lead(req, None)

    assert called["n"] == 0
    assert response.notifications[0].status == "needs_assignment"


@pytest.mark.asyncio
async def test_wati_failure_recorded_as_failed_status(monkeypatch):
    async def fake_resolve(codes):
        return {"INV_GW_552": ResolvedProject(
            code="INV_GW_552", found=True, property_name="38 Avenue",
            sales_person="Krutika", sales_person_number="919769235443",
        )}

    async def fake_send(**kwargs):
        return {"ok": False, "dry_run": False, "provider_message_id": None, "error": "http_500: server error"}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)
    monkeypatch.setattr(lead_router.wati_service, "send_salesperson_notification", fake_send)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552"])
    response, http_status = await lead_router.route_lead(req, None)

    assert http_status == 207
    assert response.notifications[0].status == "failed"
    assert "http_500" in response.notifications[0].error


@pytest.mark.asyncio
async def test_cosmos_lookup_failure_produces_failed_status_not_a_crash(monkeypatch):
    async def fake_resolve(codes):
        raise RuntimeError("Cosmos connection refused")

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552"])
    response, http_status = await lead_router.route_lead(req, None)  # must not raise

    assert response.notifications[0].status == "failed"
    assert "cosmos_lookup_failed" in response.notifications[0].error
    assert http_status == 207


@pytest.mark.asyncio
async def test_repeated_request_same_idempotency_key_does_not_resend(monkeypatch):
    send_calls = []

    async def fake_resolve(codes):
        return {"INV_GW_552": ResolvedProject(
            code="INV_GW_552", found=True, property_name="38 Avenue",
            sales_person="Krutika", sales_person_number="919769235443",
        )}

    async def fake_send(**kwargs):
        send_calls.append(kwargs)
        return {"ok": True, "dry_run": True, "provider_message_id": "msg-1", "error": None}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)
    monkeypatch.setattr(lead_router.wati_service, "send_salesperson_notification", fake_send)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552"])
    key = "direct_website:lead-dup-1"

    first_response, first_status = await lead_router.route_lead(req, key)
    second_response, second_status = await lead_router.route_lead(req, key)

    assert first_status == 200
    assert second_status == 200
    assert len(send_calls) == 1
    assert second_response.notifications[0].status == "sent"
    assert second_response.notifications[0].wati_message_id == "msg-1"
    assert second_response.lead_id == first_response.lead_id


@pytest.mark.asyncio
async def test_concurrent_requests_same_idempotency_key_no_duplicate_send(monkeypatch):
    """The end-to-end version of the routing_log-level concurrency test -
    two genuinely concurrent route_lead() calls for the SAME key must
    result in exactly one WATI send."""
    send_calls = []

    async def fake_resolve(codes):
        await asyncio.sleep(0.02)  # simulate real Cosmos latency
        return {"INV_GW_552": ResolvedProject(
            code="INV_GW_552", found=True, property_name="38 Avenue",
            sales_person="Krutika", sales_person_number="919769235443",
        )}

    async def fake_send(**kwargs):
        send_calls.append(kwargs)
        await asyncio.sleep(0.02)  # simulate real WATI latency
        return {"ok": True, "dry_run": True, "provider_message_id": "msg-concurrent", "error": None}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)
    monkeypatch.setattr(lead_router.wati_service, "send_salesperson_notification", fake_send)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552"])
    key = "direct_website:lead-concurrent-1"

    results = await asyncio.gather(
        lead_router.route_lead(req, key),
        lead_router.route_lead(req, key),
    )

    assert len(send_calls) == 1  # exactly one WATI call across both concurrent requests
    for response, http_status in results:
        assert http_status in (200, 207)  # the "processing, not yet recorded" case can be 207


@pytest.mark.asyncio
async def test_audit_log_never_stores_full_phone_numbers(monkeypatch, tmp_path):
    async def fake_resolve(codes):
        return {"INV_GW_552": ResolvedProject(
            code="INV_GW_552", found=True, property_name="38 Avenue",
            sales_person="Krutika", sales_person_number="919769235443",
        )}

    async def fake_send(**kwargs):
        return {"ok": True, "dry_run": True, "provider_message_id": "msg-1", "error": None}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)
    monkeypatch.setattr(lead_router.wati_service, "send_salesperson_notification", fake_send)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552"])
    response, http_status = await lead_router.route_lead(req, "direct_website:lead-mask-1")

    # Full numbers that must NEVER appear anywhere in the persisted log
    full_lead_phone = "919876543210"
    full_salesperson_phone = "919769235443"

    raw_log_text = (tmp_path / "routing_log.json").read_text()
    assert full_lead_phone not in raw_log_text
    assert full_salesperson_phone not in raw_log_text

    data = json.loads(raw_log_text)
    record = data["requests"]["direct_website:lead-mask-1"]
    assert record["leadPhoneLast4"] == "...3210"
    assert record["notifications"][0]["salesPersonNumberMasked"] == "...5443"

    # The API RESPONSE must also be masked (see lead_router.py docstring -
    # both chatbot callers log response bodies on non-2xx/207 outcomes).
    assert response.notifications[0].sales_person_number == "...5443"


@pytest.mark.asyncio
async def test_dry_run_end_to_end_uses_real_wati_service(monkeypatch):
    """Unlike the other tests, this one does NOT mock wati_service.send_
    salesperson_notification - it lets the real dry-run logic run, only
    mocking the Cosmos resolver, to prove the whole pipeline behaves
    correctly with WATI_DRY_RUN left at its default (true)."""
    async def fake_resolve(codes):
        return {"INV_GW_552": ResolvedProject(
            code="INV_GW_552", found=True, property_name="38 Avenue",
            sales_person="Krutika", sales_person_number="919769235443",
        )}

    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)

    req = SaveAndRouteRequest(source="direct_website", phone="9876543210", project_codes=["INV_GW_552"], name="Rituja")
    response, http_status = await lead_router.route_lead(req, None)

    assert http_status == 200
    assert response.notifications[0].status == "sent"
    assert response.notifications[0].wati_message_id is None  # dry-run never gets a real provider id


@pytest.mark.asyncio
async def test_missing_project_codes_raises_value_error():
    req = SaveAndRouteRequest(source="direct_website", phone="9876543210")
    with pytest.raises(ValueError):
        await lead_router.route_lead(req, None)
