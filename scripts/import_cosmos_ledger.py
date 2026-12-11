"""Seed the local idempotency ledger (state/routing_log.json) from the
Cosmos `lead-routing-events` container, before Cosmos is shut down.

  python scripts/import_cosmos_ledger.py --from <export>/cosmos/indihomes-db/lead-routing-events.json
  python scripts/import_cosmos_ledger.py --from <file> --state-dir /opt/lead-routing/state   # on the VM

Why: with COSMOS_LOG_CONTAINER set, Cosmos was the authoritative record of
which leads were already routed. Moving to the VM with the local file and
no history would let a bot retry of an old idempotency key notify a
salesperson a second time.

- Strips Cosmos system fields (_rid, _etag, ...); keyed by idempotencyKey.
- Never overwrites a key already in the local file (the local record is
  newer), so it is safe to run twice.
- Refuses to touch an existing file it cannot parse.
- Atomic write (tmp + os.replace), the same as the service.
- Prints counts only: entries hold a lead id and masked phone digits.
"""
import argparse
import json
import os
import sys


def merge(existing: dict, docs: list) -> tuple[dict, int, int, int]:
    requests = existing.setdefault("requests", {})
    added = kept = skipped = 0
    for doc in docs:
        key = (doc.get("idempotencyKey") or doc.get("id")) if isinstance(doc, dict) else None
        if not key:
            skipped += 1
            continue
        if key in requests:
            kept += 1
            continue
        clean = {k: v for k, v in doc.items() if not k.startswith("_")}
        clean["id"] = clean["idempotencyKey"] = key
        requests[key] = clean
        added += 1
    return existing, added, kept, skipped


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", required=True, help="exported lead-routing-events.json (a JSON array)")
    ap.add_argument("--state-dir", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state"))
    args = ap.parse_args(argv)

    with open(args.src, encoding="utf-8") as f:
        docs = json.load(f)
    if not isinstance(docs, list):
        print("source is not a JSON array of documents", file=sys.stderr)
        return 2

    path = os.path.join(args.state_dir, "routing_log.json")
    existing = {"requests": {}}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                existing = json.load(f)
            if not isinstance(existing, dict) or not isinstance(existing.get("requests", {}), dict):
                raise ValueError("not a {\"requests\": {...}} object")
        except (ValueError, json.JSONDecodeError) as exc:
            print(f"{path} exists but cannot be parsed ({exc}); not touching it", file=sys.stderr)
            return 1

    merged, added, kept, skipped = merge(existing, docs)
    os.makedirs(args.state_dir, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, sort_keys=True)
    os.replace(tmp, path)
    print(f"{len(docs)} Cosmos ledger documents: {added} added, {kept} already in the local log, {skipped} without a key")
    print(f"{path}: {len(merged['requests'])} entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
