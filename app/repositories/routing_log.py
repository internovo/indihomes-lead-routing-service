"""Authoritative idempotency + audit store for routing requests.

PRODUCTION (Cosmos configured): the `lead-routing-events` container is
the SOURCE OF TRUTH, not a best-effort mirror. Idempotency is enforced
with a genuine atomic claim - Cosmos's create_item() fails with a 409
Conflict if a document with that `id` already exists in that partition,
and that uniqueness check is enforced by the database itself, not by
this process. That is what makes it safe across multiple service
replicas / ephemeral hosting: two replicas racing on the same
X-Idempotency-Key both call create_item() with id=idempotencyKey; only
one can possibly win, and Cosmos - not either replica's memory - is the
referee.

Container layout (see README "Creating the lead-routing-events
container"): id = idempotencyKey, partition key path = /idempotencyKey.

LOCAL DEV FALLBACK (no Cosmos configured): a local JSON file
(state/routing_log.json) plus an in-process asyncio.Lock keyed by
idempotency key. This is NOT safe across multiple processes or hosts -
it exists purely so the service (and its test suite) runs without a
real Cosmos account. Production deployments MUST configure
COSMOS_ENDPOINT/COSMOS_KEY/COSMOS_LOG_CONTAINER; see README "Multi-
instance / idempotency behavior".

Document lifecycle, both backends:
  1. claim_or_get(key, new_doc) -> (owned=True, doc=new_doc)
     This caller is now the sole owner of this idempotency key. It
     must resolve projects and send WATI messages itself, then call
     finalize().
  2. claim_or_get(key, new_doc) -> (owned=False, doc=<existing>)
     Someone else already holds or has finished this key.
       - doc["status"] == "processing": a genuinely concurrent request
         is still in flight RIGHT NOW. The caller must NOT resolve
         projects or call WATI at all - just build a response from
         doc["notifications"] as they stand (see lead_router.py). This
         is what makes "two concurrent requests, same key" safe: only
         the winner of the create_item() race ever calls WATI.
       - doc["status"] == "complete": a PRIOR, finished request used
         this key. The caller may selectively retry only the project
         codes that aren't already "sent" (existing behavior), then
         call finalize() again to update the record.
  3. finalize(key, doc) persists the final/updated document.

Crash recovery: if the true owner crashes after claiming but before
finalizing, the key would otherwise be stuck "processing" forever (a
production incident, not just an inconvenience - that lead's
salesperson notification would silently never retry). Both backends
detect and self-heal this:
  - Cosmos: a "processing" doc older than STALE_PROCESSING_SECONDS is
    taken over via an ETag-conditioned replace_item (so two rescuers
    racing each other still only let one win).
  - Local file: an asyncio.Lock is the liveness signal. If you can
    read a "processing" doc at all, the original claimer's lock object
    cannot still be held (the SAME process would have blocked you on
    `await lock.acquire()` instead) - so it is always safe to take
    over. This only happens after a same-process crash-and-restart.

Privacy: callers MUST mask phone numbers (see app/utils/phone.py
mask_phone()) before ever calling finalize() - this module does not
mask on your behalf, because it has no way to tell a phone-number
field from any other string. See lead_router.py.
"""
import asyncio
import json
import os
from datetime import datetime, timezone
from typing import Optional

from app.config import get_settings
from app.services.cosmos_client_factory import is_cosmos_configured
from app.utils.logger import get_logger

logger = get_logger("routing_log")

_STATE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "state")
_LOG_PATH = os.path.join(_STATE_DIR, "routing_log.json")

_cosmos_client = None
_cosmos_container = None
_cosmos_init_attempted = False

_local_locks: dict[str, asyncio.Lock] = {}

# How long a "processing" document can sit unfinished before another
# request is allowed to assume the original owner crashed and take
# over. Long enough that a normal Cosmos-resolve + WATI-send (a few
# seconds, worst case a handful of retries) never gets rescued out from
# under itself; short enough that a genuine crash doesn't block a real
# lead's salesperson notification for long.
STALE_PROCESSING_SECONDS = 120


class ConfigurationError(Exception):
    """Raised when Cosmos IS configured (endpoint+key present) but the
    log container specifically can't be reached - a real production
    misconfiguration, distinct from "Cosmos not configured at all"
    (a valid, supported local-dev state)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _age_seconds(iso_ts: str) -> float:
    try:
        dt = datetime.strptime(iso_ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except (TypeError, ValueError):
        # Unparseable/missing timestamp - treat as infinitely stale so a
        # corrupt record can still be rescued rather than jamming the
        # key forever.
        return float("inf")


def is_cosmos_backed() -> bool:
    settings = get_settings()
    return bool(is_cosmos_configured(settings) and settings.cosmos_log_container)


# --------------------------------------------------------------------
# Cosmos backend
# --------------------------------------------------------------------

def _get_cosmos_container():
    global _cosmos_client, _cosmos_container, _cosmos_init_attempted
    if _cosmos_container is not None:
        return _cosmos_container
    if _cosmos_init_attempted:
        return None
    _cosmos_init_attempted = True

    settings = get_settings()
    if not is_cosmos_backed():
        return None

    try:
        from app.services.cosmos_client_factory import build_cosmos_client
        _cosmos_client = build_cosmos_client(settings)
        database = _cosmos_client.get_database_client(settings.cosmos_database)
        _cosmos_container = database.get_container_client(settings.cosmos_log_container)
        logger.info("Connected to Cosmos log container %s/%s", settings.cosmos_database, settings.cosmos_log_container)
    except Exception as exc:  # noqa: BLE001
        logger.error("Could not connect to Cosmos log container %s: %s", settings.cosmos_log_container, exc)
        _cosmos_container = None
    return _cosmos_container


async def close() -> None:
    global _cosmos_client, _cosmos_container, _cosmos_init_attempted
    if _cosmos_client is not None:
        await _cosmos_client.close()
    _cosmos_client = None
    _cosmos_container = None
    _cosmos_init_attempted = False


def _if_match_not_modified():
    from azure.core import MatchConditions
    return MatchConditions.IfNotModified


async def _cosmos_claim_or_get(idempotency_key: str, new_doc: dict) -> tuple[bool, dict]:
    from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosHttpResponseError

    container = _get_cosmos_container()
    if container is None:
        raise ConfigurationError(
            "COSMOS_LOG_CONTAINER is configured but the container could not be reached - "
            "refusing to silently fall back to the non-authoritative local file in production."
        )

    doc = dict(new_doc)
    doc["id"] = idempotency_key
    doc["idempotencyKey"] = idempotency_key
    doc["status"] = "processing"
    doc["createdAt"] = _now_iso()

    try:
        created = await container.create_item(body=doc)
        return True, created
    except CosmosResourceExistsError:
        pass  # fall through to the read-and-decide path below

    try:
        existing = await container.read_item(item=idempotency_key, partition_key=idempotency_key)
    except CosmosHttpResponseError as exc:
        raise ConfigurationError(f"Could not read existing routing-log document after a create conflict: {exc}")

    if existing.get("status") == "processing" and _age_seconds(existing.get("createdAt", "")) > STALE_PROCESSING_SECONDS:
        logger.warning(
            "Idempotency key %s stuck in 'processing' for over %ss - assuming the original "
            "owner crashed before finalizing; taking over via ETag-conditioned replace.",
            idempotency_key, STALE_PROCESSING_SECONDS,
        )
        rescue_doc = dict(new_doc)
        rescue_doc["id"] = idempotency_key
        rescue_doc["idempotencyKey"] = idempotency_key
        rescue_doc["status"] = "processing"
        rescue_doc["createdAt"] = _now_iso()
        try:
            replaced = await container.replace_item(
                item=idempotency_key, body=rescue_doc,
                etag=existing.get("_etag"), match_condition=_if_match_not_modified(),
            )
            return True, replaced
        except CosmosHttpResponseError:
            # Someone else rescued (or finished) it in the meantime -
            # re-read once more and report not-owned with whatever is
            # there now, rather than assuming stale data.
            try:
                existing = await container.read_item(item=idempotency_key, partition_key=idempotency_key)
            except CosmosHttpResponseError:
                pass

    return False, existing


async def _cosmos_finalize(idempotency_key: str, doc: dict) -> None:
    from azure.cosmos.exceptions import CosmosHttpResponseError

    container = _get_cosmos_container()
    if container is None:
        raise ConfigurationError("COSMOS_LOG_CONTAINER is configured but unreachable during finalize().")

    doc = dict(doc)
    doc["id"] = idempotency_key
    doc["idempotencyKey"] = idempotency_key
    doc["updatedAt"] = _now_iso()
    doc["status"] = "complete"

    etag = doc.pop("_etag", None)
    try:
        if etag:
            await container.replace_item(item=idempotency_key, body=doc, etag=etag, match_condition=_if_match_not_modified())
        else:
            await container.replace_item(item=idempotency_key, body=doc)
    except CosmosHttpResponseError as exc:
        # Precondition failed (etag mismatch, e.g. a rescuer took over
        # between our claim and our finalize) or any other write error.
        # Logged loudly, not raised: the in-memory `doc` we computed is
        # still what we return to THIS request's caller, so the HTTP
        # response stays correct even though this particular write lost
        # a race. The next request for this key re-reads whatever is
        # actually in Cosmos and reconciles from there.
        logger.error(
            "Finalize write to Cosmos failed for %s (this request's own response is still correct): %s",
            idempotency_key, exc,
        )


# --------------------------------------------------------------------
# Local-file backend (dev/test fallback only - see module docstring)
# --------------------------------------------------------------------

def _get_local_lock(key: str) -> asyncio.Lock:
    lock = _local_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _local_locks[key] = lock
    return lock


def _read_raw() -> dict:
    try:
        with open(_LOG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {"requests": {}}
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        logger.warning("Local routing log missing or unreadable (%s) - starting fresh.", exc)
        return {"requests": {}}


def _write_raw(data: dict) -> None:
    os.makedirs(_STATE_DIR, exist_ok=True)
    tmp_path = _LOG_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp_path, _LOG_PATH)


async def _local_claim_or_get(idempotency_key: str, new_doc: dict) -> tuple[bool, dict]:
    # The lock serializes ALL calls (claim through finalize) for this
    # key within this process - a second concurrent asyncio task blocks
    # on `await lock.acquire()` until the first has fully finished. That
    # means this backend can only ever OBSERVE a "processing" doc after
    # a same-process crash-and-restart (a live in-progress owner would
    # still be holding this exact Lock object, so we'd be blocked, not
    # reading its document) - so it is always safe to take over one we
    # can see. See module docstring, "Crash recovery".
    lock = _get_local_lock(idempotency_key)
    await lock.acquire()

    data = _read_raw()
    existing = data.get("requests", {}).get(idempotency_key)

    if existing is not None and existing.get("status") == "complete":
        # Lock stays held - caller must call finalize() (even just to
        # re-persist the same doc) to release it.
        return False, existing

    if existing is not None and existing.get("status") == "processing":
        logger.warning(
            "Local idempotency key %s was left 'processing' (a prior crash, since a live "
            "owner would have blocked this call instead) - taking over.",
            idempotency_key,
        )

    doc = dict(new_doc)
    doc["id"] = idempotency_key
    doc["idempotencyKey"] = idempotency_key
    doc["status"] = "processing"
    doc["createdAt"] = _now_iso()
    data.setdefault("requests", {})[idempotency_key] = doc
    _write_raw(data)
    # Deliberately not released - held until finalize() releases it.
    return True, doc


async def _local_finalize(idempotency_key: str, doc: dict) -> None:
    doc = dict(doc)
    doc["id"] = idempotency_key
    doc["idempotencyKey"] = idempotency_key
    doc["updatedAt"] = _now_iso()
    doc["status"] = "complete"
    doc.pop("_etag", None)

    data = _read_raw()
    data.setdefault("requests", {})[idempotency_key] = doc
    _write_raw(data)

    lock = _local_locks.get(idempotency_key)
    if lock is not None and lock.locked():
        lock.release()


# --------------------------------------------------------------------
# Public, backend-agnostic API - this is what lead_router.py calls.
# --------------------------------------------------------------------

async def claim_or_get(idempotency_key: str, new_doc: dict) -> tuple[bool, dict]:
    """Atomically claims `idempotency_key` if nobody holds it (or the
    prior holder is stale-dead). Returns (owned, doc) - see module
    docstring for what each caller must do with each outcome."""
    if not idempotency_key:
        raise ValueError("idempotency_key must not be empty")
    if is_cosmos_backed():
        return await _cosmos_claim_or_get(idempotency_key, new_doc)
    return await _local_claim_or_get(idempotency_key, new_doc)


async def finalize(idempotency_key: str, doc: dict) -> None:
    """Persists the final (or updated, for a retry-on-complete) state
    for `idempotency_key`. Must be called exactly once by whichever
    caller claim_or_get() told owned=True, or by a retry-on-complete
    caller updating an already-"complete" document."""
    if not idempotency_key:
        logger.warning("finalize called with empty idempotency_key - ignoring.")
        return
    if is_cosmos_backed():
        await _cosmos_finalize(idempotency_key, doc)
        return
    await _local_finalize(idempotency_key, doc)


async def get_record(idempotency_key: str) -> Optional[dict]:
    """Read-only lookup for diagnostics only (see README "How to
    inspect failed notifications") - route_lead()'s own logic never
    calls this, since claim_or_get() already returns the existing doc
    when relevant."""
    if not idempotency_key:
        return None
    if is_cosmos_backed():
        from azure.cosmos.exceptions import CosmosResourceNotFoundError
        container = _get_cosmos_container()
        if container is None:
            return None
        try:
            return await container.read_item(item=idempotency_key, partition_key=idempotency_key)
        except CosmosResourceNotFoundError:
            return None
    return _read_raw().get("requests", {}).get(idempotency_key)
