"""Build the local idempotency ledger (state/routing_log.json) the service
reads on the VM, from every ledger the old deployment kept:

  - the Cosmos `lead-routing-events` container, from the IndiHomes export
    (a JSON array), so nothing depends on Cosmos still being up;
  - the App Service's own local state/routing_log.json, if it has one
    (a {"requests": {...}} object), so no recent entry is missed.

  python scripts/import_cosmos_ledger.py \
      --from <export>/cosmos/indihomes-db/lead-routing-events.json \
      --from <copy of the App Service state/routing_log.json> \
      --state-dir /opt/indihomes-lead-routing/state

Why: a bot retry of an idempotency key the VM has never seen would notify
a salesperson a second time.

- Cosmos system fields (_rid, _etag, ...) are dropped. Records are keyed by
  idempotencyKey.
- When a key is in more than one place (sources or the existing file), the
  better record is kept: "complete" beats anything else, then the newer
  updatedAt/createdAt. On a tie the record already there stays. Running it
  twice changes nothing.
- It refuses to touch an existing file it cannot parse, and refuses a
  source in neither format.
- Atomic write (tmp + os.replace), the same as the service.
- Prints counts only: entries hold a lead id and masked phone digits.
"""
import argparse
import json
import os
import sys


def records(source) -> list:
    """Either format -> a list of documents. ValueError for anything else."""
    if isinstance(source, list):
        return source
    if isinstance(source, dict) and isinstance(source.get("requests"), dict):
        return list(source["requests"].values())
    raise ValueError('neither a JSON array (Cosmos export) nor a {"requests": {...}} ledger')


def _rank(doc: dict) -> tuple:
    return (doc.get("status") == "complete", str(doc.get("updatedAt") or doc.get("createdAt") or ""))


def merge(existing: dict, docs: list) -> tuple[dict, int, int, int]:
    requests = existing.setdefault("requests", {})
    added = kept = skipped = 0
    for doc in docs:
        key = (doc.get("idempotencyKey") or doc.get("id")) if isinstance(doc, dict) else None
        if not key:
            skipped += 1
            continue
        clean = {k: v for k, v in doc.items() if not k.startswith("_")}
        clean["id"] = clean["idempotencyKey"] = key
        if key in requests and _rank(clean) <= _rank(requests[key]):
            kept += 1
            continue
        added += key not in requests
        requests[key] = clean
    return existing, added, kept, skipped


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="srcs", action="append", required=True,
                    help="a ledger to merge in: the exported lead-routing-events.json, or a routing_log.json (repeatable)")
    ap.add_argument("--state-dir", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state"))
    args = ap.parse_args(argv)

    sources = []
    for src in args.srcs:
        try:
            with open(src, encoding="utf-8") as f:
                sources.append((src, records(json.load(f))))
        except (ValueError, json.JSONDecodeError) as exc:
            print(f"{src}: {exc}; nothing written", file=sys.stderr)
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

    merged = existing
    for src, docs in sources:
        merged, added, kept, skipped = merge(merged, docs)
        replaced = len(docs) - added - kept - skipped
        print(f"{os.path.basename(src)}: {len(docs)} records, {added} new, {replaced} replaced an older one, "
              f"{kept} already there, {skipped} without a key")
    os.makedirs(args.state_dir, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, sort_keys=True)
    os.replace(tmp, path)
    print(f"{path}: {len(merged['requests'])} entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
