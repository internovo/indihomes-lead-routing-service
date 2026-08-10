from app.utils.idempotency import build_key


def test_prefers_header_value():
    key = build_key("direct_website:lead-123", "direct_website", "919876543210", "site_visit_scheduled", ["INV_GW_552"])
    assert key == "direct_website:lead-123"


def test_falls_back_to_source_lead_id():
    key = build_key(None, "meta_ads", "919876543210", "details_shared", ["INV_GW_552"], source_lead_id="abc")
    assert key == "meta_ads:abc"


def test_falls_back_to_deterministic_hash_when_nothing_else_available():
    key1 = build_key(None, "direct_website", "919876543210", "wip", ["INV_GW_552", "INV_KDE_608"])
    key2 = build_key(None, "direct_website", "919876543210", "wip", ["INV_KDE_608", "INV_GW_552"])  # different order
    assert key1 == key2  # codes are sorted before hashing, so order shouldn't matter
    assert key1.startswith("direct_website:hash:")


def test_hash_differs_for_different_inputs():
    key1 = build_key(None, "direct_website", "919876543210", "wip", ["INV_GW_552"])
    key2 = build_key(None, "direct_website", "919876543211", "wip", ["INV_GW_552"])
    assert key1 != key2
