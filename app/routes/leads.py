"""POST /api/v1/leads/save-and-route - see the plan section 5 for the
full contract. This route is intentionally thin: auth check, then hand
straight to lead_router.route_lead(), which owns every actual rule.
"""
from fastapi import APIRouter, Header, HTTPException, Response

from app.config import get_settings
from app.repositories.routing_log import ConfigurationError
from app.schemas.leads import SaveAndRouteRequest, SaveAndRouteResponse
from app.services import lead_router, propog_projects
from app.services.cosmos_client_factory import is_cosmos_configured
from app.utils.logger import get_logger

logger = get_logger("routes.leads")

router = APIRouter()


def _check_secret(provided: str | None) -> None:
    settings = get_settings()
    expected = settings.lead_routing_shared_secret
    if not expected:
        # Misconfiguration, not a caller error - fail loudly rather than
        # silently accepting every request with no auth at all.
        logger.error("LEAD_ROUTING_SHARED_SECRET is not set on this deployment")
        raise HTTPException(status_code=500, detail="Routing service is not configured with a shared secret")
    if not provided or provided != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing X-Lead-Routing-Secret")


@router.post("/api/v1/leads/save-and-route", response_model=SaveAndRouteResponse)
async def save_and_route(
    req: SaveAndRouteRequest,
    response: Response,
    x_lead_routing_secret: str | None = Header(default=None),
    x_idempotency_key: str | None = Header(default=None),
):
    _check_secret(x_lead_routing_secret)

    if not req.phone or not (req.phone or "").strip():
        raise HTTPException(status_code=400, detail="phone is required")

    settings = get_settings()
    if settings.project_source == "propog" and not propog_projects.is_configured(settings):
        logger.error("PROJECT_SOURCE=propog but PROPOG_COMPAT_URL / PROPOG_COMPAT_TOKEN are not both set - cannot resolve any project")
        raise HTTPException(status_code=500, detail="Routing service is not configured (propOG project lookup unavailable)")
    if settings.project_source == "cosmos" and not is_cosmos_configured(settings):
        # Required Cosmos variables missing entirely - a clean 500 with
        # a safe, generic message, not a stack trace. See README
        # "Validate the complete flow" - this is the check that lets an
        # operator confirm the service fails loudly (not silently) when
        # misconfigured, before ever going near WATI_DRY_RUN=false.
        logger.error("Neither COSMOS_CONNECTION_STRING nor COSMOS_ENDPOINT+COSMOS_KEY are configured - cannot resolve any project")
        raise HTTPException(status_code=500, detail="Routing service is not configured (Cosmos project lookup unavailable)")

    try:
        result, http_status = await lead_router.route_lead(req, x_idempotency_key)
    except ValueError as exc:
        # project_codes missing/empty - see lead_router.route_lead().
        raise HTTPException(status_code=400, detail=str(exc))
    except ConfigurationError as exc:
        # Idempotency store (COSMOS_LOG_CONTAINER) or Cosmos field
        # validation is misconfigured - same "fail loudly, not silently"
        # contract, distinct 500 message so this is distinguishable in
        # logs from the endpoint-level Cosmos check above.
        logger.error("Configuration error while routing lead: %s", exc)
        raise HTTPException(status_code=500, detail="Routing service configuration error - see server logs")

    response.status_code = http_status
    return result
