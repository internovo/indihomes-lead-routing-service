from app.schemas.leads import SaveAndRouteRequest


def test_all_project_codes_dedupes_and_merges_singular():
    req = SaveAndRouteRequest(
        source="direct_website",
        phone="9876543210",
        project_codes=["INV_GW_552", "INV_GW_552"],
        project_code="INV_KDE_608",
    )
    assert req.all_project_codes() == ["INV_GW_552", "INV_KDE_608"]


def test_all_project_codes_accepts_string_for_project_codes_field():
    req = SaveAndRouteRequest(source="meta_ads", phone="9876543210", project_codes="INV_GW_552")
    assert req.all_project_codes() == ["INV_GW_552"]


def test_all_project_codes_empty_when_nothing_provided():
    req = SaveAndRouteRequest(source="meta_ads", phone="9876543210")
    assert req.all_project_codes() == []
