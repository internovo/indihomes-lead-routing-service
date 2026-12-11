"""scripts/import_cosmos_ledger.py: the Cosmos ledger becomes the local
routing_log.json the service reads, without overwriting newer entries."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import import_cosmos_ledger  # noqa: E402

from app.repositories import routing_log  # noqa: E402

DOC = {"id": "meta_ads:abc", "idempotencyKey": "meta_ads:abc", "status": "complete", "outcome": "all_sent",
       "notifications": [{"projectCode": "INV_GW_552", "status": "sent"}], "projectCodes": ["INV_GW_552"],
       "_rid": "x", "_etag": "y", "_ts": 1, "_self": "s", "_attachments": "a"}


def run(tmp_path, docs, existing=None):
    src = tmp_path / "events.json"
    src.write_text(json.dumps(docs), encoding="utf-8")
    state = tmp_path / "state"
    if existing is not None:
        state.mkdir()
        (state / "routing_log.json").write_text(existing if isinstance(existing, str) else json.dumps(existing), encoding="utf-8")
    code = import_cosmos_ledger.main(["--from", str(src), "--state-dir", str(state)])
    path = state / "routing_log.json"
    try:
        return code, json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return code, None


def test_imports_without_system_fields(tmp_path):
    code, data = run(tmp_path, [DOC, {"status": "no key"}])
    assert code == 0
    entry = data["requests"]["meta_ads:abc"]
    assert not [k for k in entry if k.startswith("_")]
    assert entry["notifications"][0]["status"] == "sent"


def test_never_overwrites_a_local_entry_and_is_rerunnable(tmp_path):
    local = {"requests": {"meta_ads:abc": {"id": "meta_ads:abc", "status": "complete", "outcome": "local-newer"}}}
    code, data = run(tmp_path, [DOC], existing=local)
    assert code == 0 and data["requests"]["meta_ads:abc"]["outcome"] == "local-newer"
    code, again = run(tmp_path, [DOC])  # second run over its own output
    assert again == data


def test_merges_the_app_service_local_ledger_too_keeping_the_better_record(tmp_path):
    cosmos = tmp_path / "events.json"
    cosmos.write_text(json.dumps([DOC, {**DOC, "id": "meta_ads:old", "idempotencyKey": "meta_ads:old",
                                         "status": "processing", "createdAt": "2026-08-01T00:00:00Z"}]), encoding="utf-8")
    local = tmp_path / "app_service_routing_log.json"
    local.write_text(json.dumps({"requests": {
        "meta_ads:old": {"id": "meta_ads:old", "status": "complete", "outcome": "all_sent", "updatedAt": "2026-08-01T00:01:00Z"},
        "wati:new": {"id": "wati:new", "idempotencyKey": "wati:new", "status": "complete", "updatedAt": "2026-12-10T09:00:00Z"},
    }}), encoding="utf-8")
    state = tmp_path / "state"
    args = ["--from", str(cosmos), "--from", str(local), "--state-dir", str(state)]
    assert import_cosmos_ledger.main(args) == 0
    data = json.loads((state / "routing_log.json").read_text(encoding="utf-8"))
    assert sorted(data["requests"]) == ["meta_ads:abc", "meta_ads:old", "wati:new"]
    assert data["requests"]["meta_ads:old"]["status"] == "complete"  # complete beats processing
    before = (state / "routing_log.json").read_text(encoding="utf-8")
    assert import_cosmos_ledger.main(args) == 0
    assert (state / "routing_log.json").read_text(encoding="utf-8") == before


def test_refuses_a_source_in_neither_format(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"something": 1}), encoding="utf-8")
    assert import_cosmos_ledger.main(["--from", str(bad), "--state-dir", str(tmp_path / "state")]) == 2
    assert not (tmp_path / "state").exists()


def test_refuses_an_unparseable_local_file(tmp_path):
    code, _ = run(tmp_path, [DOC], existing="{not json")
    assert code == 1
    assert (tmp_path / "state" / "routing_log.json").read_text(encoding="utf-8") == "{not json"


@pytest.mark.asyncio
async def test_service_treats_an_imported_key_as_already_seen(tmp_path, monkeypatch):
    run(tmp_path, [DOC])
    monkeypatch.setattr(routing_log, "_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(routing_log, "_LOG_PATH", str(tmp_path / "state" / "routing_log.json"))
    monkeypatch.setattr(routing_log, "_local_locks", {})
    owned, doc = await routing_log.claim_or_get("meta_ads:abc", {"status": "pending"})
    assert owned is False  # a "complete" record: the router re-sends nothing already sent
    assert doc["notifications"][0]["status"] == "sent"
