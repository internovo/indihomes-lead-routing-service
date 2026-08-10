import asyncio

import pytest

from app.repositories import routing_log


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """Every test gets its own throwaway state dir AND a fresh local-lock
    table - without resetting _local_locks, a lock acquired (and left
    held) by one test's "owned but never finalized" scenario would
    deadlock a later test that reuses the same idempotency key string."""
    monkeypatch.setattr(routing_log, "_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(routing_log, "_LOG_PATH", str(tmp_path / "routing_log.json"))
    monkeypatch.setattr(routing_log, "_local_locks", {})
    yield


@pytest.mark.asyncio
async def test_first_claim_is_owned():
    owned, doc = await routing_log.claim_or_get("key-1", {"leadId": "lead-1", "notifications": []})
    assert owned is True
    assert doc["status"] == "processing"
    assert doc["leadId"] == "lead-1"


@pytest.mark.asyncio
async def test_finalize_then_reclaim_sees_complete():
    owned, doc = await routing_log.claim_or_get("key-2", {"leadId": "lead-2", "notifications": []})
    assert owned is True
    doc["notifications"] = [{"projectCode": "INV_GW_552", "status": "sent"}]
    await routing_log.finalize("key-2", doc)

    owned2, doc2 = await routing_log.claim_or_get("key-2", {"leadId": "lead-2-again", "notifications": []})
    assert owned2 is False
    assert doc2["status"] == "complete"
    assert doc2["notifications"][0]["status"] == "sent"


@pytest.mark.asyncio
async def test_two_concurrent_claims_only_one_wins_and_no_duplicate_work():
    """This is the 'two concurrent requests, same idempotency key' case.
    Local backend uses a per-key asyncio.Lock, so the second task
    genuinely blocks until the first calls finalize() - simulated here
    with an explicit yield point (asyncio.sleep(0)) inside the first
    task's critical section to prove the second task really does wait
    rather than just happening to run second."""
    winner_did_work = []
    loser_saw = []

    async def task_a():
        owned, doc = await routing_log.claim_or_get("key-concurrent", {"leadId": "lead-a", "notifications": []})
        if owned:
            winner_did_work.append("a")
            await asyncio.sleep(0.05)  # simulate real work (Cosmos resolve + WATI send)
            doc["notifications"] = [{"projectCode": "INV_GW_552", "status": "sent"}]
            await routing_log.finalize("key-concurrent", doc)
        else:
            loser_saw.append(("a", doc.get("status")))

    async def task_b():
        await asyncio.sleep(0.01)  # start slightly after task_a to make the race deterministic
        owned, doc = await routing_log.claim_or_get("key-concurrent", {"leadId": "lead-b", "notifications": []})
        if owned:
            winner_did_work.append("b")
            doc["notifications"] = [{"projectCode": "INV_GW_552", "status": "sent"}]
            await routing_log.finalize("key-concurrent", doc)
        else:
            loser_saw.append(("b", doc.get("status")))

    await asyncio.gather(task_a(), task_b())

    # Exactly one task did the real work - no duplicate send is possible
    # if only one task ever reaches the "owned" branch.
    assert len(winner_did_work) == 1
    assert winner_did_work == ["a"]
    # The other task, by construction of the local lock, only ever sees
    # the WINNER's fully-finalized "complete" doc - never "processing" -
    # see routing_log.py's module docstring on why that's guaranteed
    # for the local backend specifically.
    assert loser_saw == [("b", "complete")]


@pytest.mark.asyncio
async def test_cosmos_claim_conflict_returns_processing_without_rescue_when_fresh(monkeypatch):
    """Exercises _cosmos_claim_or_get's conflict path directly with a
    fake container, independent of local-vs-cosmos selection - this is
    the ONLY way to observe the 'processing, not stale' branch, since
    the local backend's lock design never produces it (see module
    docstring)."""
    from azure.cosmos.exceptions import CosmosResourceExistsError

    class FakeContainer:
        def __init__(self):
            self.created = []

        async def create_item(self, body):
            raise CosmosResourceExistsError(message="Conflict", status_code=409)

        async def read_item(self, item, partition_key):
            return {
                "id": item, "idempotencyKey": item, "status": "processing",
                "createdAt": routing_log._now_iso(), "leadId": "lead-owner",
                "notifications": [], "_etag": "etag-1",
            }

    fake = FakeContainer()
    monkeypatch.setattr(routing_log, "_get_cosmos_container", lambda: fake)

    owned, doc = await routing_log._cosmos_claim_or_get("key-x", {"leadId": "lead-new", "notifications": []})
    assert owned is False
    assert doc["status"] == "processing"
    assert doc["leadId"] == "lead-owner"


@pytest.mark.asyncio
async def test_cosmos_claim_rescues_stale_processing_doc(monkeypatch):
    """A 'processing' doc older than STALE_PROCESSING_SECONDS must be
    rescued (taken over) rather than left stuck forever - simulates the
    true owner having crashed after claiming but before finalizing."""
    from azure.cosmos.exceptions import CosmosResourceExistsError
    from datetime import datetime, timedelta, timezone

    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=routing_log.STALE_PROCESSING_SECONDS + 30)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    class FakeContainer:
        def __init__(self):
            self.replace_calls = []

        async def create_item(self, body):
            raise CosmosResourceExistsError(message="Conflict", status_code=409)

        async def read_item(self, item, partition_key):
            return {
                "id": item, "idempotencyKey": item, "status": "processing",
                "createdAt": old_ts, "leadId": "lead-crashed-owner",
                "notifications": [], "_etag": "etag-stale",
            }

        async def replace_item(self, item, body, etag=None, match_condition=None):
            self.replace_calls.append((item, body, etag, match_condition))
            body = dict(body)
            body["_etag"] = "etag-rescued"
            return body

    fake = FakeContainer()
    monkeypatch.setattr(routing_log, "_get_cosmos_container", lambda: fake)

    owned, doc = await routing_log._cosmos_claim_or_get("key-stale", {"leadId": "lead-rescuer", "notifications": []})
    assert owned is True
    assert doc["leadId"] == "lead-rescuer"
    assert len(fake.replace_calls) == 1
    # Rescue must be conditioned on the etag we read - an unconditioned
    # replace could stomp on a second concurrent rescuer.
    assert fake.replace_calls[0][2] == "etag-stale"


@pytest.mark.asyncio
async def test_cosmos_claim_does_not_rescue_fresh_processing_doc(monkeypatch):
    """A 'processing' doc that is NOT stale must be left alone - a live
    owner is presumably still working on it."""
    from azure.cosmos.exceptions import CosmosResourceExistsError

    class FakeContainer:
        def __init__(self):
            self.replace_calls = []

        async def create_item(self, body):
            raise CosmosResourceExistsError(message="Conflict", status_code=409)

        async def read_item(self, item, partition_key):
            return {
                "id": item, "idempotencyKey": item, "status": "processing",
                "createdAt": routing_log._now_iso(), "leadId": "lead-live-owner",
                "notifications": [], "_etag": "etag-fresh",
            }

        async def replace_item(self, *a, **k):
            self.replace_calls.append((a, k))
            raise AssertionError("must not attempt to rescue a fresh 'processing' doc")

    fake = FakeContainer()
    monkeypatch.setattr(routing_log, "_get_cosmos_container", lambda: fake)

    owned, doc = await routing_log._cosmos_claim_or_get("key-fresh", {"leadId": "lead-new", "notifications": []})
    assert owned is False
    assert doc["leadId"] == "lead-live-owner"
    assert fake.replace_calls == []
