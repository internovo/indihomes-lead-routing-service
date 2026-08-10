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

## Still open (see README "What's still open before this can go fully
live" for the full checklist)

- Real Cosmos field verification (see "Field-name honesty" above).
- WATI template approval for `salesperson_lead_notification` (spec is in
  `wati_templates/salesperson_lead_notification.json`, ready to submit).
- Real deployment: `LEAD_ROUTING_URL` / `LEAD_ROUTING_SHARED_SECRET` are
  still blank placeholders in both chatbot repos' `.env` files - this
  service and both hooks are wired but inert (silent no-op) until those
  are filled in with a real deployed URL and a matching shared secret.
