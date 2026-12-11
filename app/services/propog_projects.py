"""propOG project resolver (PROJECT_SOURCE=propog).

IndiHomes' Cosmos DB is shut down (Dec 2026); its `properties` documents
were imported into propOG's Postgres. propOG serves each project's
salesperson at

  GET {PROPOG_COMPAT_URL}/project-sales-persons?codes=INV_GW_552,INV_KDE_608
  Authorization: Bearer {PROPOG_COMPAT_TOKEN}
  -> {"success": true, "data": [{"projectCode", "id", "displayName",
                                 "buildingName", "salesPerson",
                                 "salesPersonNumber"}, ...]}

Same contract as cosmos_projects.resolve_projects: one request for the
whole batch, a dict keyed by every requested code, and the same
not_found / needs_assignment rules (results_from_docs, shared). Codes
propOG doesn't know are simply absent from `data`.

Raises on failure (unconfigured, auth refused, propOG unreachable after
retries) exactly like the Cosmos resolver does, so lead_router records
project_lookup_failed and the call stays retryable.
"""
import asyncio

import httpx

from app.config import get_settings
from app.services.cosmos_projects import ResolvedProject, results_from_docs
from app.utils.logger import get_logger

logger = get_logger("propog_projects")

# Retried: connection errors, timeouts and 5xx. Not retried: 4xx (a wrong
# token or URL won't fix itself in a second).
_RETRY_DELAYS_SECONDS = (0.5, 1.5)

# Tests swap this for an httpx.MockTransport.
_transport: httpx.AsyncBaseTransport | None = None


def is_configured(settings=None) -> bool:
    settings = settings or get_settings()
    return bool(settings.propog_compat_url and settings.propog_compat_token)


async def _fetch_rows(codes: list[str]) -> list[dict]:
    settings = get_settings()
    url = settings.propog_compat_url.rstrip("/") + "/project-sales-persons"
    headers = {"Authorization": f"Bearer {settings.propog_compat_token}"}
    last_error: Exception | None = None
    async with httpx.AsyncClient(timeout=settings.propog_compat_timeout_seconds, transport=_transport) as client:
        for attempt, delay in enumerate((0.0, *_RETRY_DELAYS_SECONDS)):
            if delay:
                await asyncio.sleep(delay)
            try:
                resp = await client.get(url, params={"codes": ",".join(codes)}, headers=headers)
            except httpx.TransportError as exc:  # connect/read errors and timeouts
                last_error = exc
                logger.warning("propOG project lookup attempt %d failed: %s", attempt + 1, type(exc).__name__)
                continue
            if resp.status_code >= 500:
                last_error = RuntimeError(f"propOG returned HTTP {resp.status_code}")
                logger.warning("propOG project lookup attempt %d: HTTP %d", attempt + 1, resp.status_code)
                continue
            if resp.status_code != 200:
                raise RuntimeError(f"propOG refused the project lookup: HTTP {resp.status_code}")
            body = resp.json()
            if not isinstance(body, dict) or body.get("success") is not True or not isinstance(body.get("data"), list):
                raise RuntimeError("propOG project lookup returned an unexpected body")
            return body["data"]
    raise RuntimeError(f"propOG unreachable after {len(_RETRY_DELAYS_SECONDS) + 1} attempts: {last_error}")


async def resolve_projects(project_codes: list[str]) -> dict[str, ResolvedProject]:
    unique_codes = sorted({c for c in project_codes if c})
    if not unique_codes:
        return {}
    if not is_configured():
        raise RuntimeError("PROPOG_COMPAT_URL and PROPOG_COMPAT_TOKEN must both be set when PROJECT_SOURCE=propog")

    rows = await _fetch_rows(unique_codes)
    docs = [{
        "code": r.get("projectCode"),
        "displayName": r.get("displayName"),
        "buildingName": r.get("buildingName"),
        "salesPersonName": r.get("salesPerson"),
        "salesPersonNumber": r.get("salesPersonNumber"),
    } for r in rows if isinstance(r, dict)]
    return results_from_docs(project_codes, docs, source="propOG")
