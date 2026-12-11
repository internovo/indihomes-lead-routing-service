# claude.md — indihomes-lead-routing-service (Phase 3)

Running decisions log for this repo. Companion to `understand.md` (the
mental model) and `README.md` (setup/API/ops). Follows the same
changelog convention as `Indihomes-chatbot-V1/claude.md` and
`Indiihomes-chatbot-phase2/claude.md`.

## Initial build (this session)

**What was asked:** implement Phase 3 of
`Indihomes_WATI_Salesperson_Routing_Implementation_Plan.docx` - a new
microservice that both chatbot backends call after their lead finalizes,
to resolve each recommended project's salesperson in Cosmos and notify
them on WhatsApp via WATI.

**Stack correction from the plan doc:** the plan's brief (section 13,
"Claude Implementation Brief") and its module table (section 7) both
describe Node.js filenames (`leadRoutingService.js`, `leadController.js`,
etc). Inspecting the actual `Indihomes-chatbot-V1` and
`Indiihomes-chatbot-phase2` repos shows both are Python/FastAPI, not
Node - confirmed via `understand.md` in each and by reading `app.py` /
`services/campaign_service.py` directly. This service was built in
Python/FastAPI instead, matching Phase 2's file-for-file conventions
(`config.py` via `pydantic-settings`, `utils/retry.py`'s `with_retry`
decorator, `utils/logger.py`, file-backed idempotency ledgers like
`sent_template_store.py`) so a developer who already knows Phase 2 can
read this repo without re-learning a different stack's idioms.

**Field-name honesty:** the plan's section 2 lists `salesPerson` /
`salesPersonNumber` as "confirmed findings" on the Cosmos `properties`
container. Nothing in the `indihomes_backend` repo snapshot available
when this was built actually selects those fields anywhere - not
`projectRoutes.js`, not `adminRoutes.js`, not the sample/backup JSON
exports under `Data Operations/Json/`. `projectName` (the project code)
IS independently confirmed the same way. Built both salesperson field
names as configurable env vars (`COSMOS_SALESPERSON_NAME_FIELD` /
`COSMOS_SALESPERSON_PHONE_FIELD`) rather than hardcoding, specifically so
this can be corrected with zero code change once verified against one
real document — see README "Field-name assumptions" and the plan's own
section 14 ("Verification Items Before Coding"), which already asks for
exactly this check.

**Safety defaults borrowed from the existing codebase, not invented
fresh:** `WATI_DRY_RUN` defaults `true`, same convention and same
reasoning as `Indihomes-chatbot-V1/crm_service.py`'s `CRM_DRY_RUN` - this
service's one dangerous action is "message a real salesperson," so it
gets the same extra-cautious default already trusted for the equivalent
CRM-write risk elsewhere in this system.

**Idempotency store is a local JSON file** (`state/routing_log.json`),
not a required Cosmos container - same pattern Phase 2 already trusts
(`utils/sent_template_store.py`, `utils/checkpoint.py`). A
`COSMOS_LOG_CONTAINER` mirror is available as an addition for a durable,
queryable audit trail across redeploys, but is optional; the service is
fully correct without it.

**Tested before considering this done:** ran the full pytest suite (21
tests - phone normalization, idempotency-key building, schema coercion,
and the orchestrator's 200/207/404 decisions, repeat-call suppression,
and `needs_assignment` skip-WATI behavior) in a throwaway venv, plus a
live `TestClient` smoke test hitting `/health` and
`/api/v1/leads/save-and-route` end to end (auth rejection, validation,
dry-run send, idempotency persistence to `state/routing_log.json`, and
the correct HTTP status per outcome) before wiring either chatbot repo.

## Chatbot integration (this session)

**`Indihomes-chatbot-V1`:** new `lead_routing_client.py`, same shape as
`crm_service.py` (`is_dry_run()`, `is_configured()`, never raises).
Wired into `_save_lead_locked()` in `app.py`, right alongside the
existing `crm_service.push_lead()` call, wrapped in its own
belt-and-suspenders try/except. `/health` now reports a `lead_routing`
field. See `Indihomes-chatbot-V1/claude.md`, "Phase 3 — Lead routing to
salesperson", for the full detail.

**`Indiihomes-chatbot-phase2`:** new
`integrations/lead_routing_client.py`, same shape as `wati_client.py` /
`indihomes_client.py` in that repo (httpx.AsyncClient, `with_retry`,
lazy singleton). Wired into `process_lead()` in
`services/campaign_service.py` only (never `process_generic_lead()` -
Generic Interest leads have no project to resolve a salesperson
against), fired after a successful WATI send in BOTH the fresh-send and
duplicate-skip branches, since the routing service's own idempotency
makes a repeat call safe and it's the only way to catch a salesperson
notification that silently failed on a prior cycle. See
`Indiihomes-chatbot-phase2/claude.md`, "Phase 3 — Lead routing to
salesperson", for the full detail.

Both integration points were functionally smoke-tested (not just
syntax-checked) with mocked HTTP layers before being considered done -
see each repo's own claude.md entry for what was exercised.

## Deployed to Azure + WATI template parameter name bug (2026-08-11)

**Deployed:** Azure App Service (`indihomes-lead-routing-service`, Linux,
Python 3.11, Central India region, resource group
`indihomes-lead-routing`), GitHub Actions CI/CD via a publish-profile
secret (the identity-federation path in Azure's Deployment Center wizard
never worked reliably - repeated "Cannot find User with name
<numeric-id>" errors across multiple auth-type attempts, root cause
never isolated; publish-profile + a hand-written workflow file was more
reliable and is what's actually running). `COSMOS_CONNECTION_STRING`
support (`app/services/cosmos_client_factory.py`) was added specifically
because the bare `COSMOS_KEY` value kept getting corrupted on manual
copy-paste into the Azure Portal's masked input field - a connection
string is one self-contained copy-button value, much harder to
partially-select by accident. Ended up NOT using the connection string
in the end anyway (see below) - `COSMOS_ENDPOINT`+`COSMOS_KEY` set via
Azure's "Advanced edit" (raw JSON) view proved the most reliable path
once every other manual-field-edit approach kept silently not saving.

**Bug found and fixed: WATI rejected every real send with a generic
400** (`"Check your template, it cannot have typos or blank text"`),
despite the payload being schema-valid and the template showing
"Approved" in WATI's dashboard. Root cause: the actual approved
template (`salesperson_lead_notification1`) uses NUMBERED placeholders -
`Property: {{1}}`, `Lead: {{2}}`, `Configuration: {{3}}`,
`Budget: {{4}}`, `Possession: {{5}}` - not named ones. WATI matches a
template parameter's `"name"` field against the LITERAL placeholder
text inside the approved template body. `_build_parameters()` was
sending descriptive names (`"property_name"`, `"lead_name"`, etc.) that
matched nothing in the actual template, so every slot silently failed
to bind and WATI rejected the whole send.

This bug was invisible to every layer of testing done before today:
- The 62-test suite passed the whole time - it only ever asserted the
  parameter *shape and order* were internally consistent, never checked
  against a real approved template's actual placeholder syntax, because
  no test in this repo has (or should have) a live WATI credential.
- Dry-run mode "worked" perfectly the whole time - dry-run logs the
  payload and returns success WITHOUT ever calling WATI, so a
  malformed-for-the-real-template payload looks identical to a correct
  one in every dry-run log line ever produced.
- The direct `/save-and-route` API tests all showed `status: "sent"` -
  because dry-run was still on for every one of those tests too.

**This is exactly why `scripts/send_test_notification.py` exists** (see
its own docstring) - it's the one path that bypasses `WATI_DRY_RUN`
for a single controlled send to a safe test number, and it's what
actually caught this. No amount of schema-level testing would have
caught a template-content mismatch; only a real send against the real
approved template could.

**Fix:** `_build_parameters()` in `app/services/wati_service.py` now
sends `"name": "1"` through `"name": "5"` instead of descriptive names -
confirmed via direct API call returning `200` and a correctly-rendered
WhatsApp message. `tests/test_wati_service.py`'s exact-parameters
assertion updated to match and pinned with a comment explaining why,
specifically so a future "cleanup" pass doesn't quietly revert this
back to more-readable-but-wrong names without re-testing against a real
send first.

**Lesson for next time a template changes:** if the approved template
body is ever edited to use named placeholders instead of numbered ones,
`_build_parameters()`'s five `"name"` values need updating to match -
and MUST be re-verified with a real send (`send_test_notification.py`
to your own number) before trusting it, because a wrong name here fails
as a generic, unhelpful 400 - not a clear "unknown parameter X" error
that would point you at the actual problem.

## Still open (see README "What's still open before this can go fully
live" for the full checklist)

- ~~Real Cosmos field verification~~ — done; `salesPerson`,
  `salesPersonNumber`, `displayName` all confirmed against a real
  document (`INV_GW_552`).
- ~~WATI template approval~~ — done; `salesperson_lead_notification1` is
  live and approved. Parameter names fixed to match its numbered
  placeholders (see above).
- ~~Deployment~~ — done; live on Azure App Service, both chatbots'
  `LEAD_ROUTING_URL` pointed at it, both confirmed `configured, DRY-RUN`.
- **Still open:** `WATI_DRY_RUN=false` has not been set anywhere yet -
  the service is fully proven correct end-to-end (real Cosmos resolve,
  real idempotency writes, real WATI send confirmed via the test
  script) but still in dry-run for the actual `/save-and-route` path
  used by both chatbots. Flipping this is the one remaining step
  between "everything works" and "salespeople actually get notified."

## IndiHomes retired: propOG as the project source, move to the VM (2026-12-11)

Branch `feat/indihomes-retirement`. **The runbook below is written, not run.** Nothing in Azure or on any server was changed.

IndiHomes' Cosmos DB (`indihomes-db`) is being shut down. Its `properties` documents were imported into propOG's Postgres, and propOG serves the salesperson per project at `GET /compat/indihomes/api/v1/project-sales-persons?codes=A,B` (Bearer token).

Code:
- `PROJECT_SOURCE=propog|cosmos` (default `cosmos`: a deploy changes nothing until it is flipped). `propog` uses `app/services/propog_projects.py`: one request per batch, 10 s timeout, two retries on connection errors, timeouts and 5xx, none on 4xx. Same not_found / needs_assignment rules as Cosmos (`results_from_docs`, shared).
- New settings: `PROJECT_SOURCE`, `PROPOG_COMPAT_URL`, `PROPOG_COMPAT_TOKEN` (= propOG's `INDIHOMES_COMPAT_TOKEN`), `PROPOG_COMPAT_TIMEOUT_SECONDS`.
- `/health` reports `project_source` and `project_source_configured`. The save-and-route 500 pre-check follows the active source.
- The failure label is now `project_lookup_failed` (was `cosmos_lookup_failed`). Nothing parses it, and old ledger entries keep the old text.
- `azure-cosmos` is never imported in propog mode (asserted). It stays in `requirements.txt` for `PROJECT_SOURCE=cosmos` and a Cosmos-backed ledger.
- `scripts/import_cosmos_ledger.py --from ... [--from ...]` builds `state/routing_log.json` from the exported Cosmos `lead-routing-events` container plus the App Service's own local `routing_log.json`. A key found in more than one keeps the better record: `complete` first, then the newest. Running it again changes nothing.
- `.github/workflows/deploy.yml` now runs tests only. It no longer deploys to the App Service.

### Runbook: move to the VM (`indihomes-prod-az`, beside the bots)

Do it in order. Each step has its rollback.

1. **Prerequisite:** propOG's compat API is live and answers with the token (propOG `.context/indihomes-retired.md`, steps 1–3). From the bots' VM:
   `curl -s -H "Authorization: Bearer $T" "http://172.16.0.4:3001/compat/indihomes/api/v1/project-sales-persons?codes=INV_GW_552"` returns `"success":true`.
2. **Read (don't change) the App Service settings.** Azure Portal → `indihomes-lead-routing-service` → Environment variables. Note `COSMOS_LOG_CONTAINER`, `WATI_DRY_RUN`, `WATI_API_ENDPOINT`, `WATI_TEMPLATE_NAME` and `LEAD_ROUTING_SHARED_SECRET`. The VM gets the **same** `WATI_DRY_RUN`.
3. **Carry the ledger over.** This is always done, from two places, so that no old idempotency key can be routed twice:
   - **Cosmos part, from the IndiHomes export** (it keeps working after Cosmos is gone): `cosmos/indihomes-db/lead-routing-events.json`, 19 documents, the latest from 2026-08-12.
     - While Cosmos is still up, check in Data Explorer that the container still holds 19. If it holds more, re-export that container first.
   - **The App Service's local ledger, if there is one:** `site/wwwroot/state/routing_log.json`. Download it read-only from Kudu (Portal → `indihomes-lead-routing-service` → Advanced Tools → Debug console, or `https://indihomes-lead-routing-service.scm.azurewebsites.net/api/vfs/site/wwwroot/state/routing_log.json`). If the file doesn't exist, the Cosmos part is the whole ledger.
   - Copy both files to the VM (for example `/tmp/ledger/`), then run:
     `cd /opt/indihomes-lead-routing && sudo -u leadrouting .venv/bin/python scripts/import_cosmos_ledger.py --from /tmp/ledger/lead-routing-events.json --from /tmp/ledger/routing_log.json --state-dir /opt/indihomes-lead-routing/state`
     (Leave out the second `--from` if there was no local file.)
   - Expect "lead-routing-events.json: 19 records, 19 new" plus the local file's count.
   - **Run it again right after step 6** with a fresh download of the App Service file. That picks up anything the App Service routed until the bots moved; entries the VM has made meanwhile stay.
   - Then delete `/tmp/ledger/` (it holds lead ids and masked phone digits).
   *Rollback:* delete `state/routing_log.json`.
4. **Install** (as the bots were: `git archive` + `scp`, no CI deploy).
   - `sudo useradd --system --no-create-home --shell /usr/sbin/nologin leadrouting`.
   - Code in `/opt/indihomes-lead-routing`, owned by root. `python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
   - `mkdir state && chown leadrouting:leadrouting state`: the only writable path. The local ledger lives there.
   - Env file `/etc/indihomes/lead-routing.env` (beside the bots' `v1.env` and `phase2.env`), `root:leadrouting`, mode `0640`:
     ```
     LEAD_ROUTING_SHARED_SECRET=<same as the bots>
     PROJECT_SOURCE=propog
     PROPOG_COMPAT_URL=http://172.16.0.4:3001/compat/indihomes/api/v1
     PROPOG_COMPAT_TOKEN=<propOG INDIHOMES_COMPAT_TOKEN>
     COSMOS_LOG_CONTAINER=
     WATI_API_ENDPOINT=<as on the App Service>
     WATI_API_KEY=<as on the App Service>
     WATI_TEMPLATE_NAME=<as on the App Service>
     WATI_DRY_RUN=<as on the App Service>
     ENVIRONMENT=production
     ```
     (No Cosmos variables: in propog mode with a blank `COSMOS_LOG_CONTAINER`, nothing reads them.)
   - `/etc/systemd/system/indihomes-lead-routing.service`:
     ```ini
     [Unit]
     Description=IndiHomes lead routing service
     After=network-online.target
     Wants=network-online.target

     [Service]
     User=leadrouting
     Group=leadrouting
     WorkingDirectory=/opt/indihomes-lead-routing
     EnvironmentFile=/etc/indihomes/lead-routing.env
     ExecStart=/opt/indihomes-lead-routing/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8080
     Restart=on-failure
     RestartSec=5
     NoNewPrivileges=true
     ProtectSystem=strict
     ProtectHome=true
     PrivateTmp=true
     ReadWritePaths=/opt/indihomes-lead-routing/state

     [Install]
     WantedBy=multi-user.target
     ```
     One process only: the local ledger is not safe across replicas (README "Multi-instance").
   - `sudo systemctl daemon-reload && sudo systemctl enable --now indihomes-lead-routing`.
   *Rollback:* `systemctl disable --now indihomes-lead-routing`. Nothing points at it yet.
5. **Check it.** `curl -s 127.0.0.1:8080/health` must show:
   - `"project_source":"propog"`, `"project_source_configured":true`;
   - `idempotency_backend` = LOCAL FILE;
   - `wati_dry_run` equal to the App Service's.
   Also check `journalctl -u indihomes-lead-routing` shows no traceback.
6. **Point the bots at it.** Back up `/etc/indihomes/v1.env` and `/etc/indihomes/phase2.env`, then set `LEAD_ROUTING_URL=http://127.0.0.1:8080` in both (the shared secret is unchanged). Restart `indihomes-v1` and `indihomes-phase2` the usual way: only after 60 s with no nginx traffic. Each bot's `/health` must report lead routing `configured`.
   *Rollback:* restore both env-file backups and restart. This only works while Cosmos is still up. Leads routed on the VM in between are not in the Cosmos ledger, so a retry of one of those could notify twice.
7. **48 h clean** means:
   - every new bot lead has a ledger entry with `sent` or `needs_assignment`;
   - no `project_lookup_failed` in `journalctl -u indihomes-lead-routing`;
   - `/health` unchanged.
   Then the owner deletes, in Azure (not done here):
   - App Service `indihomes-lead-routing-service`
   - App Service plan `ASP-indihomesleadrouting-81f0`
   - Managed identity `id-indihomes-lead-routing`
   - Resource group `indihomes-lead-routing` (last, once empty)
   - and the GitHub secret `AZURE_WEBAPP_PUBLISH_PROFILE`, now unused.
   *Rollback:* none after deletion. That is why it waits 48 h.
