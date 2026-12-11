"""Cosmos DB project resolver.

Resolves a batch of project codes (e.g. ["INV_GW_552", "INV_KDE_608"])
against the SAME `indihomes-db` / `properties` container the existing
admin backend reads (see indihomes_backend/AzureRoutes/projectRoutes.js
and configs/AzureCosmosDb.js) - one parameterized query for the whole
batch, never one query per code.

Field-name note (see README "Field-name assumptions" and .env.example):
`projectName` is CONFIRMED as the stable project-code field - every
route in the existing admin backend (fetchProjectByName,
fetchAdminPaginatedFilteredProjectList, fetchSimilarProjectList, ...)
queries `c.projectName` with values shaped exactly like the plan doc's
example ("INV_GW_552"). `salesPerson` / `salesPersonNumber` /
`displayName` are configurable via COSMOS_SALESPERSON_NAME_FIELD /
COSMOS_SALESPERSON_PHONE_FIELD / COSMOS_PROPERTY_NAME_FIELD
specifically so they can be corrected with an env var change, no code
change, once verified against a real Cosmos document (see the plan's
own "Verification Items Before Coding", item 1, and README's
"Field-name assumptions" - still not independently confirmed against a
live document as of this writing).

Every configured field name is validated against an identifier
allowlist (app/utils/field_validation.py) before it is interpolated
into the SELECT/WHERE clause - see _build_query().
"""
from dataclasses import dataclass
from typing import Optional

from app.config import get_settings
from app.services.cosmos_client_factory import build_cosmos_client, is_cosmos_configured
from app.utils.field_validation import validate_field_name
from app.utils.logger import get_logger
from app.utils.phone import is_valid_phone, mask_phone, normalize_phone

logger = get_logger("cosmos_projects")

_cosmos_client = None
_cosmos_container = None


@dataclass
class ResolvedProject:
    code: str
    found: bool
    property_name: str = ""
    sales_person: str = ""
    sales_person_number: str = ""
    needs_assignment: bool = False
    reason: str = ""  # "not_found" | "needs_assignment" | ""


def _get_container():
    """Lazy singleton async Cosmos container client, same lazy-init
    pattern as the chatbot repos' get_wati_client()/get_indihomes_client()."""
    global _cosmos_client, _cosmos_container
    if _cosmos_container is not None:
        return _cosmos_container

    settings = get_settings()
    if not is_cosmos_configured(settings):
        raise RuntimeError(
            "Neither COSMOS_CONNECTION_STRING nor COSMOS_ENDPOINT+COSMOS_KEY are configured - "
            "the routing service cannot resolve projects without one of them."
        )

    _cosmos_client = build_cosmos_client(settings)
    database = _cosmos_client.get_database_client(settings.cosmos_database)
    _cosmos_container = database.get_container_client(settings.cosmos_properties_container)
    return _cosmos_container


async def close() -> None:
    """Call on app shutdown so the underlying aiohttp session closes
    cleanly instead of leaking a warning into the logs."""
    global _cosmos_client, _cosmos_container
    if _cosmos_client is not None:
        await _cosmos_client.close()
    _cosmos_client = None
    _cosmos_container = None


def _build_query() -> tuple[str, str, str, str, str]:
    """Validates every configured field name against the identifier
    allowlist, then builds the SELECT. Returns the query text plus the
    four field names (so callers can read the response back out by the
    same aliases without re-deriving them)."""
    settings = get_settings()
    code_field = validate_field_name(settings.cosmos_project_code_field, "COSMOS_PROJECT_CODE_FIELD")
    name_field = validate_field_name(settings.cosmos_salesperson_name_field, "COSMOS_SALESPERSON_NAME_FIELD")
    phone_field = validate_field_name(settings.cosmos_salesperson_phone_field, "COSMOS_SALESPERSON_PHONE_FIELD")
    property_name_field = validate_field_name(settings.cosmos_property_name_field, "COSMOS_PROPERTY_NAME_FIELD")

    # Field names come from server-side config (.env), never from the
    # request body, and are now allowlist-validated above - only
    # @projectCodes (actual request data) is parameterized, which is
    # the correct split for Cosmos SQL (you can only parameterize
    # VALUES, never property/column names).
    query = (
        f"SELECT c.id, c.{code_field} AS code, c.{property_name_field} AS propertyNameField, "
        f"c.displayName, c.buildingName, "
        f"c.{name_field} AS salesPersonName, c.{phone_field} AS salesPersonNumber "
        f"FROM c WHERE ARRAY_CONTAINS(@projectCodes, c.{code_field})"
    )
    return query, code_field, name_field, phone_field


async def resolve_projects(project_codes: list[str]) -> dict[str, ResolvedProject]:
    """One parameterized query for the whole batch. Returns a dict keyed
    by the ORIGINAL requested code (not deduped/reordered) so callers
    can iterate project_codes and always find an entry - `found=False`
    for codes with no matching document, `needs_assignment=True` for
    codes that resolved but are missing a usable salesperson name/phone."""
    unique_codes = sorted({c for c in project_codes if c})
    if not unique_codes:
        return {}

    query, *_ = _build_query()

    container = _get_container()
    docs = []
    async for item in container.query_items(
        query=query,
        parameters=[{"name": "@projectCodes", "value": unique_codes}],
    ):
        docs.append(item)

    return results_from_docs(project_codes, docs, source="Cosmos properties container")


def results_from_docs(project_codes: list[str], docs: list[dict], source: str) -> dict[str, ResolvedProject]:
    """Turns project documents into one ResolvedProject per requested
    code. Shared with propog_projects.py so both sources apply the same
    not_found / needs_assignment rules. Each doc carries the keys the
    Cosmos query aliases: code, salesPersonName, salesPersonNumber,
    propertyNameField, displayName, buildingName."""
    by_code = {doc.get("code"): doc for doc in docs if doc.get("code")}

    results: dict[str, ResolvedProject] = {}
    for requested_code in project_codes:
        doc = by_code.get(requested_code)
        if doc is None:
            results[requested_code] = ResolvedProject(code=requested_code, found=False, reason="not_found")
            logger.warning("Project code %s not found in %s", requested_code, source)
            continue

        sales_person = (doc.get("salesPersonName") or "").strip()
        raw_phone = (doc.get("salesPersonNumber") or "").strip()
        phone = normalize_phone(raw_phone)

        if not sales_person or not is_valid_phone(phone):
            results[requested_code] = ResolvedProject(
                code=requested_code,
                found=True,
                property_name=_pick_property_name(doc),
                sales_person=sales_person,
                sales_person_number=phone,
                needs_assignment=True,
                reason="needs_assignment",
            )
            # Phone masked here even though it's already invalid/unusable -
            # "don't store/log the full number" applies regardless of
            # validity (see README "Privacy / logging").
            logger.warning(
                "Project %s resolved but has no valid salesperson assignment (name=%r, phone=%s)",
                requested_code, sales_person, mask_phone(phone) or "(none)",
            )
            continue

        results[requested_code] = ResolvedProject(
            code=requested_code,
            found=True,
            property_name=_pick_property_name(doc),
            sales_person=sales_person,
            sales_person_number=phone,
        )

    return results


def _pick_property_name(doc: dict) -> str:
    """Verified order per the implementation plan section 6: the
    configured COSMOS_PROPERTY_NAME_FIELD (aliased `propertyNameField`
    in the query - default `displayName`) first, then `buildingName`,
    then the project code field itself as a last-resort fallback (never
    blank if the document exists at all)."""
    return doc.get("propertyNameField") or doc.get("displayName") or doc.get("buildingName") or doc.get("code") or ""
