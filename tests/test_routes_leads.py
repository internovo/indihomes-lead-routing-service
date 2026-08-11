import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.repositories import routing_log
from app.services import cosmos_projects
from app.services.cosmos_projects import ResolvedProject


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(routing_log, "_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(routing_log, "_LOG_PATH", str(tmp_path / "routing_log.json"))
    monkeypatch.setattr(routing_log, "_local_locks", {})
    monkeypatch.setenv("LEAD_ROUTING_SHARED_SECRET", "test-secret")
    monkeypatch.setenv("COSMOS_ENDPOINT", "https://fake.documents.azure.com:443/")
    monkeypatch.setenv("COSMOS_KEY", "fake-key")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client():
    return TestClient(app)


def test_missing_secret_returns_401(client):
    r = client.post("/api/v1/leads/save-and-route", json={
        "source": "direct_website", "phone": "9876543210", "project_codes": ["INV_GW_552"],
    })
    assert r.status_code == 401


def test_invalid_secret_returns_401(client):
    r = client.post("/api/v1/leads/save-and-route",
                     json={"source": "direct_website", "phone": "9876543210", "project_codes": ["INV_GW_552"]},
                     headers={"X-Lead-Routing-Secret": "wrong-secret"})
    assert r.status_code == 401


def test_missing_phone_returns_400(client):
    r = client.post("/api/v1/leads/save-and-route",
                     json={"source": "direct_website", "phone": "", "project_codes": ["INV_GW_552"]},
                     headers={"X-Lead-Routing-Secret": "test-secret"})
    assert r.status_code == 400


def test_missing_project_codes_returns_400(client):
    r = client.post("/api/v1/leads/save-and-route",
                     json={"source": "direct_website", "phone": "9876543210"},
                     headers={"X-Lead-Routing-Secret": "test-secret"})
    assert r.status_code == 400


def test_invalid_payload_missing_required_field_returns_422(client):
    # `source` is a required field on the schema - FastAPI/Pydantic itself
    # rejects this before it ever reaches lead_router.
    r = client.post("/api/v1/leads/save-and-route",
                     json={"phone": "9876543210", "project_codes": ["INV_GW_552"]},
                     headers={"X-Lead-Routing-Secret": "test-secret"})
    assert r.status_code == 422


def test_cosmos_not_configured_returns_500(client, monkeypatch):
    monkeypatch.setenv("COSMOS_ENDPOINT", "")
    monkeypatch.setenv("COSMOS_KEY", "")
    # Belt-and-suspenders alongside conftest.py's env_file=None: a
    # connection string alone is also sufficient for is_cosmos_configured()
    # to return True (see app/services/cosmos_client_factory.py), so this
    # must be cleared too or this test would silently attempt a real
    # Cosmos connection using whatever happens to be in the environment.
    monkeypatch.setenv("COSMOS_CONNECTION_STRING", "")
    get_settings.cache_clear()
    r = client.post("/api/v1/leads/save-and-route",
                     json={"source": "direct_website", "phone": "9876543210", "project_codes": ["INV_GW_552"]},
                     headers={"X-Lead-Routing-Secret": "test-secret"})
    assert r.status_code == 500
    assert "not configured" in r.json()["detail"].lower()


def test_valid_request_end_to_end(client, monkeypatch):
    async def fake_resolve(codes):
        return {"INV_GW_552": ResolvedProject(
            code="INV_GW_552", found=True, property_name="38 Avenue",
            sales_person="Krutika", sales_person_number="919769235443",
        )}
    monkeypatch.setattr(cosmos_projects, "resolve_projects", fake_resolve)

    r = client.post("/api/v1/leads/save-and-route",
                     json={"source": "direct_website", "phone": "9876543210", "project_codes": ["INV_GW_552"]},
                     headers={"X-Lead-Routing-Secret": "test-secret", "X-Idempotency-Key": "direct_website:route-test-1"})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["notifications"][0]["status"] == "sent"
    assert body["notifications"][0]["sales_person_number"] == "****5443"  # masked in the response too


def test_health_endpoint_reports_idempotency_backend(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert "idempotency_backend" in body
    assert "LOCAL FILE" in body["idempotency_backend"]  # no COSMOS_LOG_CONTAINER set in this test env
