"""Shared helper for constructing an async Cosmos client from settings.

Both app/services/cosmos_projects.py and app/repositories/routing_log.py
need to open a Cosmos connection - this is the one place that decision
lives, so both stay in sync automatically.

Prefers COSMOS_CONNECTION_STRING when set (a single, self-contained
value copied via one button in the Portal's Keys blade - see
app/config.py's docstring on cosmos_connection_string for why this
exists: the bare COSMOS_ENDPOINT+COSMOS_KEY pair has repeatedly proven
fragile to manual copy-paste in practice). Falls back to
COSMOS_ENDPOINT+COSMOS_KEY otherwise.
"""
from app.config import Settings


def build_cosmos_client(settings: Settings):
    """Returns a new azure.cosmos.aio.CosmosClient. Raises RuntimeError
    with a clear message if neither auth method is configured - callers
    catch this the same way they already catch a missing-Cosmos-config
    error (see cosmos_projects.py's _get_container())."""
    from azure.cosmos.aio import CosmosClient

    if settings.cosmos_connection_string:
        return CosmosClient.from_connection_string(settings.cosmos_connection_string)

    if settings.cosmos_endpoint and settings.cosmos_key:
        return CosmosClient(settings.cosmos_endpoint, credential=settings.cosmos_key)

    raise RuntimeError(
        "Neither COSMOS_CONNECTION_STRING nor COSMOS_ENDPOINT+COSMOS_KEY are fully "
        "configured - cannot connect to Cosmos."
    )


def is_cosmos_configured(settings: Settings) -> bool:
    return bool(settings.cosmos_connection_string or (settings.cosmos_endpoint and settings.cosmos_key))
