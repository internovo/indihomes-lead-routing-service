import pytest

from app.config import get_settings
from app.services import cosmos_projects
from app.utils.field_validation import InvalidFieldNameError


class FakeAsyncIterator:
    def __init__(self, items):
        self._items = items

    def __aiter__(self):
        self._iter = iter(self._items)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


class FakeContainer:
    def __init__(self, docs, raise_on_query=None):
        self._docs = docs
        self._raise_on_query = raise_on_query

    def query_items(self, query, parameters):
        if self._raise_on_query:
            raise self._raise_on_query
        return FakeAsyncIterator(self._docs)


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_resolve_found_with_valid_assignment(monkeypatch):
    docs = [{
        "code": "INV_GW_552", "propertyNameField": "38 Avenue", "displayName": "38 Avenue",
        "buildingName": "Building A", "salesPersonName": "Krutika", "salesPersonNumber": "9876543210",
    }]
    monkeypatch.setattr(cosmos_projects, "_get_container", lambda: FakeContainer(docs))

    result = await cosmos_projects.resolve_projects(["INV_GW_552"])
    p = result["INV_GW_552"]
    assert p.found is True
    assert p.needs_assignment is False
    assert p.property_name == "38 Avenue"
    assert p.sales_person == "Krutika"
    assert p.sales_person_number == "919876543210"


@pytest.mark.asyncio
async def test_resolve_unknown_project_not_found(monkeypatch):
    monkeypatch.setattr(cosmos_projects, "_get_container", lambda: FakeContainer([]))

    result = await cosmos_projects.resolve_projects(["INV_UNKNOWN"])
    p = result["INV_UNKNOWN"]
    assert p.found is False
    assert p.reason == "not_found"


@pytest.mark.asyncio
async def test_resolve_missing_salesperson_name_needs_assignment(monkeypatch):
    docs = [{
        "code": "INV_GW_552", "displayName": "38 Avenue",
        "salesPersonName": "", "salesPersonNumber": "9876543210",
    }]
    monkeypatch.setattr(cosmos_projects, "_get_container", lambda: FakeContainer(docs))

    result = await cosmos_projects.resolve_projects(["INV_GW_552"])
    p = result["INV_GW_552"]
    assert p.found is True
    assert p.needs_assignment is True
    assert p.reason == "needs_assignment"


@pytest.mark.asyncio
async def test_resolve_invalid_salesperson_number_needs_assignment(monkeypatch):
    docs = [{
        "code": "INV_GW_552", "displayName": "38 Avenue",
        "salesPersonName": "Krutika", "salesPersonNumber": "12345",  # garbage, not a real phone
    }]
    monkeypatch.setattr(cosmos_projects, "_get_container", lambda: FakeContainer(docs))

    result = await cosmos_projects.resolve_projects(["INV_GW_552"])
    p = result["INV_GW_552"]
    assert p.found is True
    assert p.needs_assignment is True
    assert p.reason == "needs_assignment"


@pytest.mark.asyncio
async def test_resolve_cosmos_lookup_failure_propagates(monkeypatch):
    monkeypatch.setattr(cosmos_projects, "_get_container", lambda: FakeContainer([], raise_on_query=RuntimeError("Cosmos is down")))

    with pytest.raises(RuntimeError, match="Cosmos is down"):
        await cosmos_projects.resolve_projects(["INV_GW_552"])


@pytest.mark.asyncio
async def test_resolve_empty_codes_returns_empty_without_querying(monkeypatch):
    called = {"n": 0}

    def blow_up():
        called["n"] += 1
        raise AssertionError("should not query Cosmos for an empty code list")

    monkeypatch.setattr(cosmos_projects, "_get_container", blow_up)
    result = await cosmos_projects.resolve_projects([])
    assert result == {}
    assert called["n"] == 0


@pytest.mark.asyncio
async def test_property_name_fallback_order(monkeypatch):
    # propertyNameField (configured field) blank -> falls back to displayName -> buildingName -> code
    docs = [{
        "code": "INV_GW_552", "propertyNameField": "", "displayName": "",
        "buildingName": "Building A", "salesPersonName": "Krutika", "salesPersonNumber": "9876543210",
    }]
    monkeypatch.setattr(cosmos_projects, "_get_container", lambda: FakeContainer(docs))
    result = await cosmos_projects.resolve_projects(["INV_GW_552"])
    assert result["INV_GW_552"].property_name == "Building A"


def test_invalid_configured_field_name_raises_before_querying(monkeypatch):
    monkeypatch.setenv("COSMOS_PROJECT_CODE_FIELD", "projectName; DROP TABLE")
    get_settings.cache_clear()
    with pytest.raises(InvalidFieldNameError):
        cosmos_projects._build_query()
    get_settings.cache_clear()
