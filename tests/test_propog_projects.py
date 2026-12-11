"""propog_projects.resolve_projects against a mocked propOG (httpx.MockTransport).
No network. Same contract as test_cosmos_projects.py."""
import json
import os
import subprocess
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.services import propog_projects

URL = "http://propog.test/compat/indihomes/api/v1"


@pytest.fixture(autouse=True)
def _propog_env(monkeypatch):
    monkeypatch.setenv("PROJECT_SOURCE", "propog")
    monkeypatch.setenv("PROPOG_COMPAT_URL", URL)
    monkeypatch.setenv("PROPOG_COMPAT_TOKEN", " test-token\n")  # stripped like every other secret
    monkeypatch.setattr(propog_projects, "_RETRY_DELAYS_SECONDS", (0, 0))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def mock(monkeypatch, *responses):
    """Each response: (status, body) or an exception to raise. Returns the request log."""
    seen = []
    queue = list(responses)

    def handler(request):
        seen.append(request)
        r = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(r, Exception):
            raise r
        status, body = r
        return httpx.Response(status, json=body)

    monkeypatch.setattr(propog_projects, "_transport", httpx.MockTransport(handler))
    return seen


ROWS = [
    {"projectCode": "INV_GW_552", "id": "1", "displayName": "38 Avenue", "buildingName": None,
     "salesPerson": "Test Person", "salesPersonNumber": "9800000001"},
    {"projectCode": "INV_KDE_608", "id": "2", "displayName": "", "buildingName": "Tower B",
     "salesPerson": "", "salesPersonNumber": ""},
]


@pytest.mark.asyncio
async def test_one_request_for_the_batch_with_bearer_token(monkeypatch):
    seen = mock(monkeypatch, (200, {"success": True, "data": ROWS}))
    result = await propog_projects.resolve_projects(["INV_KDE_608", "INV_GW_552", "INV_GW_552", "INV_NOPE"])
    assert len(seen) == 1
    req = seen[0]
    assert str(req.url).startswith(URL + "/project-sales-persons?")
    assert req.url.params["codes"] == "INV_GW_552,INV_KDE_608,INV_NOPE"  # deduped, sorted
    assert req.headers["authorization"] == "Bearer test-token"
    assert set(result) == {"INV_KDE_608", "INV_GW_552", "INV_NOPE"}


@pytest.mark.asyncio
async def test_found_needs_assignment_and_not_found(monkeypatch):
    mock(monkeypatch, (200, {"success": True, "data": ROWS}))
    result = await propog_projects.resolve_projects(["INV_GW_552", "INV_KDE_608", "INV_NOPE"])
    ok = result["INV_GW_552"]
    assert ok.found and not ok.needs_assignment
    assert ok.property_name == "38 Avenue" and ok.sales_person == "Test Person"
    assert ok.sales_person_number == "919800000001"
    na = result["INV_KDE_608"]
    assert na.found and na.needs_assignment and na.reason == "needs_assignment"
    assert na.property_name == "Tower B"  # displayName blank -> buildingName
    nf = result["INV_NOPE"]
    assert not nf.found and nf.reason == "not_found"


@pytest.mark.asyncio
async def test_empty_codes_make_no_request(monkeypatch):
    seen = mock(monkeypatch, (500, {}))
    assert await propog_projects.resolve_projects([]) == {}
    assert await propog_projects.resolve_projects(["", None]) == {}
    assert seen == []


@pytest.mark.asyncio
async def test_retries_5xx_and_transport_errors_then_succeeds(monkeypatch):
    seen = mock(monkeypatch, (502, {}), httpx.ConnectTimeout("slow"), (200, {"success": True, "data": ROWS}))
    result = await propog_projects.resolve_projects(["INV_GW_552"])
    assert len(seen) == 3
    assert result["INV_GW_552"].found


@pytest.mark.asyncio
async def test_gives_up_after_three_attempts(monkeypatch):
    seen = mock(monkeypatch, httpx.ConnectError("refused"))
    with pytest.raises(RuntimeError, match="unreachable after 3 attempts"):
        await propog_projects.resolve_projects(["INV_GW_552"])
    assert len(seen) == 3


@pytest.mark.asyncio
async def test_401_is_not_retried(monkeypatch):
    seen = mock(monkeypatch, (401, {"success": False, "message": "Unauthorized"}))
    with pytest.raises(RuntimeError, match="HTTP 401"):
        await propog_projects.resolve_projects(["INV_GW_552"])
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_unexpected_body_raises(monkeypatch):
    mock(monkeypatch, (200, {"projects": []}))
    with pytest.raises(RuntimeError, match="unexpected body"):
        await propog_projects.resolve_projects(["INV_GW_552"])


@pytest.mark.asyncio
async def test_unconfigured_raises_before_any_request(monkeypatch):
    monkeypatch.setenv("PROPOG_COMPAT_TOKEN", "")
    get_settings.cache_clear()
    seen = mock(monkeypatch, (200, {"success": True, "data": []}))
    with pytest.raises(RuntimeError, match="PROPOG_COMPAT_URL and PROPOG_COMPAT_TOKEN"):
        await propog_projects.resolve_projects(["INV_GW_552"])
    assert seen == []


def test_health_reports_active_source(monkeypatch):
    from app.main import app
    body = TestClient(app).get("/health").json()
    assert body["project_source"] == "propog"
    assert body["project_source_configured"] is True
    monkeypatch.setenv("PROPOG_COMPAT_URL", "")
    get_settings.cache_clear()
    assert TestClient(app).get("/health").json()["project_source_configured"] is False
    monkeypatch.setenv("PROJECT_SOURCE", "cosmos")
    get_settings.cache_clear()
    assert TestClient(app).get("/health").json()["project_source"] == "cosmos"


def test_route_500_when_propog_selected_but_unconfigured(monkeypatch):
    from app.main import app
    monkeypatch.setenv("LEAD_ROUTING_SHARED_SECRET", "test-secret")
    monkeypatch.setenv("PROPOG_COMPAT_URL", "")
    get_settings.cache_clear()
    r = TestClient(app).post("/api/v1/leads/save-and-route",
                             json={"source": "direct_website", "phone": "9876543210", "project_codes": ["INV_GW_552"]},
                             headers={"X-Lead-Routing-Secret": "test-secret"})
    assert r.status_code == 500
    assert "propog" in r.json()["detail"].lower()


def test_azure_cosmos_not_imported_at_startup_in_propog_mode():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "PROJECT_SOURCE": "propog", "PROPOG_COMPAT_URL": URL, "PROPOG_COMPAT_TOKEN": "t",
           "COSMOS_LOG_CONTAINER": "", "COSMOS_CONNECTION_STRING": "", "COSMOS_ENDPOINT": "", "COSMOS_KEY": ""}
    code = ("import app.config as c; c.Settings.model_config['env_file'] = None\n"
            "import sys, app.main\n"
            "from fastapi.testclient import TestClient\n"
            "TestClient(app.main.app).get('/health')\n"
            "print(json.dumps(sorted(m for m in sys.modules if m.startswith('azure'))))")
    out = subprocess.run([sys.executable, "-c", "import json\n" + code], cwd=root, env=env, capture_output=True, text=True, check=True)
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []
