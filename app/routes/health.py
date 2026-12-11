"""GET /health - unauthenticated, same trust boundary as every other
non-secret-gated status endpoint in the two chatbot repos (e.g.
Indihomes-chatbot-V1's GET /health)."""
from fastapi import APIRouter

from app.config import get_settings
from app.repositories import routing_log
from app.services import propog_projects, wati_service
from app.services.cosmos_client_factory import is_cosmos_configured

router = APIRouter()


@router.get("/health")
async def health():
    settings = get_settings()
    cosmos_configured = is_cosmos_configured(settings)
    cosmos_auth_mode = (
        "connection string" if settings.cosmos_connection_string
        else "endpoint+key" if cosmos_configured
        else "none"
    )
    idempotency_backend = (
        "cosmos (authoritative, multi-instance safe)"
        if routing_log.is_cosmos_backed()
        else "LOCAL FILE (dev/test fallback only - NOT safe for multiple instances/replicas)"
    )
    project_source_configured = (
        propog_projects.is_configured(settings) if settings.project_source == "propog" else cosmos_configured
    )
    return {
        "status": "ok",
        "project_source": settings.project_source,
        "project_source_configured": project_source_configured,
        "cosmos": "configured" if cosmos_configured else "NOT CONFIGURED",
        "cosmos_auth_mode": cosmos_auth_mode,
        "cosmos_log_container": settings.cosmos_log_container or "not set",
        "idempotency_backend": idempotency_backend,
        "wati": "configured" if wati_service.is_configured() else "NOT CONFIGURED",
        "wati_dry_run": wati_service.is_dry_run(),
        "environment": settings.environment,
    }
