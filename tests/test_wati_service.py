import httpx
import pytest

from app.config import get_settings
from app.services import wati_service


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_dry_run_does_not_call_http(monkeypatch):
    called = {"n": 0}

    async def fake_send_template(*a, **k):
        called["n"] += 1
        return {}

    monkeypatch.setattr(wati_service, "_send_template", fake_send_template)
    result = await wati_service.send_salesperson_notification(
        phone="919876543210", client_name="Rituja", client_phone_raw="919876500000",
        configuration="2BHK", budget="1Cr-2Cr",
    )
    assert result["ok"] is True
    assert result["dry_run"] is True
    assert called["n"] == 0


@pytest.mark.asyncio
async def test_exact_template_variables_and_recipient(monkeypatch):
    monkeypatch.setenv("WATI_DRY_RUN", "false")
    monkeypatch.setenv("WATI_API_ENDPOINT", "live-mt-server.wati.io/12345")
    monkeypatch.setenv("WATI_API_KEY", "Bearer test-key")
    monkeypatch.setenv("WATI_TEMPLATE_NAME", "salesperson_lead_notification2")
    get_settings.cache_clear()

    captured = {}

    async def fake_send_template(phone, template_name, parameters):
        captured["phone"] = phone
        captured["template_name"] = template_name
        captured["parameters"] = parameters
        return {"id": "wati-msg-1"}

    monkeypatch.setattr(wati_service, "_send_template", fake_send_template)

    result = await wati_service.send_salesperson_notification(
        phone="919876543210", client_name="Rituja", client_phone_raw="919876500000",
        configuration="2BHK", budget="1Cr-2Cr",
    )

    assert result["ok"] is True
    assert result["provider_message_id"] == "wati-msg-1"
    assert captured["phone"] == "919876543210"  # recipient = salesperson's number, unmasked (real WATI target)
    assert captured["template_name"] == "salesperson_lead_notification2"
    # 4 variables now, "1".."4" - Client Name, Mobile No (MASKED customer
    # number, not the salesperson's), Looking For, Budget. The customer
    # phone passed in (919876500000) must appear masked in the message
    # content itself, never in full.
    assert captured["parameters"] == [
        {"name": "1", "value": "Rituja"},
        {"name": "2", "value": "****0000"},
        {"name": "3", "value": "2BHK"},
        {"name": "4", "value": "1Cr-2Cr"},
    ]


@pytest.mark.asyncio
async def test_not_configured_returns_failed_without_calling_http(monkeypatch):
    monkeypatch.setenv("WATI_DRY_RUN", "false")
    monkeypatch.setenv("WATI_API_ENDPOINT", "")
    monkeypatch.setenv("WATI_API_KEY", "")
    get_settings.cache_clear()

    called = {"n": 0}

    async def fake_send_template(*a, **k):
        called["n"] += 1

    monkeypatch.setattr(wati_service, "_send_template", fake_send_template)

    result = await wati_service.send_salesperson_notification(
        phone="919876543210", client_name="Y", client_phone_raw="919876500000",
        configuration="", budget="",
    )
    assert result["ok"] is False
    assert result["error"] == "wati_not_configured"
    assert called["n"] == 0


@pytest.mark.asyncio
async def test_wati_http_failure_returns_failed_result(monkeypatch):
    monkeypatch.setenv("WATI_DRY_RUN", "false")
    monkeypatch.setenv("WATI_API_ENDPOINT", "live-mt-server.wati.io/12345")
    monkeypatch.setenv("WATI_API_KEY", "Bearer test-key")
    get_settings.cache_clear()

    async def fake_send_template(phone, template_name, parameters):
        request = httpx.Request("POST", "https://live-mt-server.wati.io/12345/api/v2/sendTemplateMessage")
        response = httpx.Response(500, request=request, text="internal error")
        raise httpx.HTTPStatusError("server error", request=request, response=response)

    monkeypatch.setattr(wati_service, "_send_template", fake_send_template)

    result = await wati_service.send_salesperson_notification(
        phone="919876543210", client_name="Y", client_phone_raw="919876500000",
        configuration="", budget="",
    )
    assert result["ok"] is False
    assert "http_500" in result["error"]


@pytest.mark.asyncio
async def test_wati_retries_and_succeeds_on_second_attempt(monkeypatch):
    monkeypatch.setenv("WATI_DRY_RUN", "false")
    monkeypatch.setenv("WATI_API_ENDPOINT", "live-mt-server.wati.io/12345")
    monkeypatch.setenv("WATI_API_KEY", "Bearer test-key")
    get_settings.cache_clear()

    import app.utils.retry as retry_module
    async def fast_sleep(_seconds):
        return None
    monkeypatch.setattr(retry_module.asyncio, "sleep", fast_sleep)

    call_count = {"n": 0}

    class FakeResponse:
        def __init__(self, status_code, json_body=None):
            self.status_code = status_code
            self._json_body = json_body or {}
            self.text = "error" if status_code >= 400 else ""

        def raise_for_status(self):
            if self.status_code >= 400:
                request = httpx.Request("POST", "https://x/api/v2/sendTemplateMessage")
                raise httpx.HTTPStatusError("boom", request=request, response=httpx.Response(self.status_code, request=request))

        def json(self):
            return self._json_body

    class FakeAsyncClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return FakeResponse(503)
            return FakeResponse(200, {"id": "wati-msg-retry-success"})

    monkeypatch.setattr(wati_service.httpx, "AsyncClient", FakeAsyncClient)

    result = await wati_service.send_salesperson_notification(
        phone="919876543210", client_name="Y", client_phone_raw="919876500000",
        configuration="", budget="",
    )
    assert call_count["n"] == 2
    assert result["ok"] is True
    assert result["provider_message_id"] == "wati-msg-retry-success"


@pytest.mark.asyncio
async def test_missing_client_phone_masks_gracefully(monkeypatch):
    """No customer phone at all (shouldn't normally happen - phone is
    required on the request schema - but must degrade cleanly, not
    crash, if it ever does)."""
    captured = {}

    async def fake_send_template(phone, template_name, parameters):
        captured["parameters"] = parameters
        return {"id": "x"}

    monkeypatch.setenv("WATI_DRY_RUN", "false")
    monkeypatch.setenv("WATI_API_ENDPOINT", "live-mt-server.wati.io/12345")
    monkeypatch.setenv("WATI_API_KEY", "Bearer test-key")
    get_settings.cache_clear()
    monkeypatch.setattr(wati_service, "_send_template", fake_send_template)

    await wati_service.send_salesperson_notification(
        phone="919876543210", client_name="Y", client_phone_raw="",
        configuration="", budget="",
    )
    assert captured["parameters"][1]["value"] == "-"  # mask_phone("") == "" -> falls back to "-"
