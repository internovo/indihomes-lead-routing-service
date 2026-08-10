# indihomes-lead-routing-service (Phase 3)

Both chatbot backends — `Indihomes-chatbot-V1` (direct website) and
`Indiihomes-chatbot-phase2` (Meta Ads / campaigns) — call this service
after their own lead-finalization step. This service resolves each
recommended project code against Cosmos DB and notifies that
project's salesperson on WhatsApp via WATI. It owns Cosmos project
lookup, salesperson resolution, WATI delivery, retries, idempotency,
and audit logs — neither chatbot backend needs Cosmos or WATI
salesperson credentials.

## Contents

- [Local setup](#local-setup)
- [Required environment variables](#required-environment-variables)
- [Cosmos DB configuration](#cosmos-db-configuration)
- [Field-name assumptions](#field-name-assumptions--read-before-going-to-production)
- [API](#api)
- [Safety switch — WATI_DRY_RUN](#safety-switch--wati_dry_run)
- [Multi-instance / idempotency behavior](#multi-instance--idempotency-behavior)
- [Creating the lead-routing-events container](#creating-the-lead-routing-events-container)
- [Configuring the shared secret](#configuring-the-shared-secret)
- [Configuring LEAD_ROUTING_URL](#configuring-lead_routing_url)
- [How to inspect failed notifications](#how-to-inspect-failed-notifications)
- [How to rotate the shared secret](#how-to-rotate-the-shared-secret)
- [Privacy / logging](#privacy--logging)
- [Production deployment](#production-deployment)
- [Rollback instructions](#rollback-instructions)
- [Validating the complete flow before going live](#validating-the-complete-flow-before-going-live)
- [What's still open before this can go fully live](#whats-still-open-before-this-can-go-fully-live)

## Local setup

```bash
python3.11 -m venv venv
source venv/bin/activate        # venv\Scripts\activate on Windows
pip install -r requirements.txt
cp .env.example .env            # fill in real values - see below
uvicorn app.main:app --reload --port 8080
```

Run tests (no live Cosmos/WATI credentials needed — every test uses a
mocked resolver/WATI/Cosmos-container double; see
[Add or improve tests](#add-or-improve-tests) below):

```bash
pytest -v
```

## Required environment variables

See `.env.example` for the full annotated list. Summary:

| Variable | Required? | Purpose |
|---|---|---|
| `LEAD_ROUTING_SHARED_SECRET` | Yes | Auth between both chatbots and this service. Same value in all three repos. |
| `COSMOS_ENDPOINT` / `COSMOS_KEY` | Yes | Project (salesperson) lookup. Without these, every request gets a clean `500` — see [Validating the complete flow](#validating-the-complete-flow-before-going-live). |
| `COSMOS_DATABASE` / `COSMOS_PROPERTIES_CONTAINER` | Yes (has defaults) | `indihomes-db` / `properties`. |
| `COSMOS_PROJECT_CODE_FIELD` / `COSMOS_SALESPERSON_NAME_FIELD` / `COSMOS_SALESPERSON_PHONE_FIELD` / `COSMOS_PROPERTY_NAME_FIELD` | Yes (has defaults) | See [Field-name assumptions](#field-name-assumptions--read-before-going-to-production). |
| `COSMOS_LOG_CONTAINER` | **Required in production** | Authoritative idempotency store. See [Multi-instance behavior](#multi-instance--idempotency-behavior). |
| `WATI_API_ENDPOINT` / `WATI_API_KEY` | Yes | Salesperson-facing WATI account. |
| `WATI_TEMPLATE_NAME` | Yes (has default) | `salesperson_lead_notification` — see `wati_templates/salesperson_lead_notification.json`. |
| `WATI_DRY_RUN` | Defaults `true` | See [Safety switch](#safety-switch--wati_dry_run). |

## Cosmos DB configuration

```env
COSMOS_ENDPOINT=https://indihomes.documents.azure.com:443/
COSMOS_KEY=<a Cosmos key — see the note below>
COSMOS_DATABASE=indihomes-db
COSMOS_PROPERTIES_CONTAINER=properties
```

The endpoint above is confirmed from the Azure portal. **`COSMOS_KEY`
is intentionally left blank in this repo's `.env`** — there was no
`.env` file (and therefore no key) available in `indihomes_backend` in
this environment to read one from, and this service should not reuse
the admin backend's write-scoped key even if one were found. Get a
**read-only** (or resource-token scoped) key for the `properties`
container from whoever manages the Azure account. Until this is set,
every `/save-and-route` call returns a clean `500` with the message
*"Routing service is not configured (Cosmos project lookup
unavailable)"* — see `app/routes/leads.py` — never a silent failure or
a stack trace.

### Field-name assumptions — READ BEFORE GOING TO PRODUCTION

| Field | Env var | Status |
|---|---|---|
| Project code (e.g. `INV_GW_552`) | `COSMOS_PROJECT_CODE_FIELD=projectName` | **Confirmed** — every route in `indihomes_backend/AzureRoutes/projectRoutes.js` and `adminRoutes.js` queries `c.projectName` with values in exactly this shape. |
| Salesperson name | `COSMOS_SALESPERSON_NAME_FIELD=salesPerson` | **NOT independently confirmed** — no route in the repo selects this field, and the sample/backup JSON exports under `Data Operations/Json/` don't contain it either. |
| Salesperson phone | `COSMOS_SALESPERSON_PHONE_FIELD=salesPersonNumber` | Same as above — not independently confirmed. |
| Property display name | `COSMOS_PROPERTY_NAME_FIELD=displayName` | Falls back to `buildingName`, then the project code itself, if blank on a given document. |

This does **not** mean the field names are wrong — production Cosmos
documents may already have `salesPerson`/`salesPersonNumber` from a
source outside this repo snapshot. It means: **pull one redacted real
document for a project with a known salesperson (e.g. `INV_GW_552`)
before flipping `WATI_DRY_RUN=false`.**

If the real field names differ, there is no code change needed — set
the corresponding env var and restart. Every configured field name is
validated against an identifier allowlist (`app/utils/field_validation.py`)
before it's interpolated into a Cosmos query, so a typo'd env var fails
loudly (a clean `500`, logged) rather than silently building a broken
or dangerous query.

## API

### `POST /api/v1/leads/save-and-route`

Headers:
```
Content-Type: application/json
X-Lead-Routing-Secret: <shared secret, required>
X-Idempotency-Key: <source>:<stable-lead-id>   (recommended, not required)
```

Request example:
```json
{
  "source": "direct_website",
  "phone": "919876543210",
  "name": "Rituja",
  "location": "Goregaon West",
  "budget": "1Cr-2Cr",
  "configuration": "2BHK",
  "possession_pref": "Near possession",
  "purpose": "Self use",
  "amenities": "Gym, parking",
  "project_codes": ["INV_GW_552"],
  "recommendations": "INV_GW_552",
  "outcome": "site_visit_scheduled",
  "source_lead_id": "optional-stable-id"
}
```

Response — all sent (`200`):
```json
{
  "success": true,
  "lead_id": "a1b2c3d4-...",
  "notifications": [
    {
      "project_code": "INV_GW_552",
      "property_name": "38 Avenue",
      "sales_person": "Krutika",
      "sales_person_number": "...5443",
      "status": "sent",
      "wati_message_id": null,
      "error": null
    }
  ]
}
```

Note `sales_person_number` is **masked in the response too**, not
just in storage — see [Privacy / logging](#privacy--logging).

Response — partial success (`207`), one project resolved, one didn't:
```json
{
  "success": true,
  "lead_id": "a1b2c3d4-...",
  "notifications": [
    { "project_code": "INV_GW_552", "status": "sent", "sales_person_number": "...5443", "...": "..." },
    { "project_code": "INV_UNKNOWN", "status": "not_found", "sales_person_number": "", "...": "..." }
  ]
}
```

`status` is one of `sent`, `failed`, `not_found`, `needs_assignment`,
or — only when a genuinely concurrent request for the same
idempotency key is still being processed elsewhere — `processing`.

HTTP status: `200` all sent, `207` partial (mixed statuses), `404`
nothing resolved at all, `400` bad request / missing `project_codes`,
`401` bad or missing secret, `500` misconfiguration (Cosmos or the
idempotency store unreachable).

### `GET /health`

Unauthenticated. Reports whether Cosmos/WATI are configured, whether
`WATI_DRY_RUN` is on, and which idempotency backend is active
(`cosmos (authoritative, multi-instance safe)` or `LOCAL FILE
(dev/test fallback only...)`).

## Safety switch — `WATI_DRY_RUN`

Defaults to `true`. While true, every WATI send is logged
(`[DRY-RUN] would send WATI template ... to ...5443 with parameters=...`
— **the phone is masked even in dry-run logs**, since the point of the
log is to review the template payload, not the recipient number) and
never actually sent.

### WATI dry-run instructions

1. Set `WATI_API_ENDPOINT` / `WATI_API_KEY` (needed even in dry-run, so
   `is_configured()` reports true and `/health` looks realistic — the
   dry-run path itself never calls out).
2. Leave `WATI_DRY_RUN=true`.
3. Send a real test request (see [Validating the complete
   flow](#validating-the-complete-flow-before-going-live)) and read the
   server logs for the `[DRY-RUN] would send...` line — confirm the
   template name, the five variables (`property_name`, `lead_name`,
   `configuration`, `budget`, `possession`) in that exact order, and
   that the masked recipient (`...NNNN`) matches the salesperson you
   expect for that project.
4. Only after that review, and after a real WATI-side test message has
   been approved by whoever owns the WATI account, set
   `WATI_DRY_RUN=false`.

## Multi-instance / idempotency behavior

`app/repositories/routing_log.py` is the full design; summary:

- **With `COSMOS_LOG_CONTAINER` set** (required in production): the
  `lead-routing-events` container is the **authoritative** idempotency
  store, not a best-effort mirror. A genuine atomic claim — Cosmos's
  `create_item()` fails with a 409 Conflict if a document with that
  `id` already exists — means two replicas racing on the same
  `X-Idempotency-Key` can only ever have one winner, enforced by
  Cosmos itself, not by either replica's memory. This is what makes
  the service safe on ephemeral hosting and with multiple replicas.
- **Crash recovery**: if the request that claimed a key crashes before
  finalizing, that key would otherwise be stuck `"processing"` forever
  — a real incident, since that lead's salesperson would silently
  never get notified. A `"processing"` document older than 120 seconds
  is automatically taken over via an ETag-conditioned replace, so two
  simultaneous "rescuers" still only let one win.
- **Without `COSMOS_LOG_CONTAINER`** (local dev / tests only): falls
  back to `state/routing_log.json` plus an in-process lock. This is
  **not** safe across multiple processes or hosts — `/health`'s
  `idempotency_backend` field says so explicitly if this fallback is
  active.
- A **repeated** request (same idempotency key, prior run already
  `"complete"`) re-sends only the project codes that weren't already
  `"sent"` — a Cosmos outage on that retry degrades affected codes to
  `"failed"` rather than losing track of ones that already succeeded.
- A **concurrent** request (same key, another request's claim is still
  `"processing"` right now) does **no** Cosmos lookup and **no** WATI
  call at all — it just reports back whatever the owner has recorded
  so far. This is what guarantees no duplicate WATI message, full stop.

## Creating the lead-routing-events container

In the Azure Portal (or via CLI/ARM), create a new container in the
`indihomes-db` database:

- **Container id**: `lead-routing-events`
- **Partition key**: `/idempotencyKey`
- **Indexing**: default is fine (no custom indexing policy required —
  the service never queries this container by anything other than
  `id`/partition key via `read_item`/`create_item`/`replace_item`).
- **Throughput**: this container is written to once (plus one update
  on a genuine retry) per `/save-and-route` call — request-unit needs
  are proportional to lead volume, not WATI message volume. Start with
  the database's shared/autoscale throughput unless lead volume is very
  high.
- **Credential**: the same `COSMOS_KEY` used for the `properties`
  container works if it has read+write scope on the database; a
  narrower credential should have at minimum `create`, `read`, and
  `replace` on this one container.

## Configuring the shared secret

Generate one securely:
```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Set the **exact same value** as `LEAD_ROUTING_SHARED_SECRET` in:
1. `indihomes-lead-routing-service/.env`
2. `Indihomes-chatbot-V1/.env`
3. `Indiihomes-chatbot-phase2/.env`

Never commit any of these `.env` files (see `.gitignore` in each repo).
In production, set this via your host's secret manager / environment
variable configuration, not a committed file.

## Configuring `LEAD_ROUTING_URL`

This variable lives in the **chatbot repos**, not this one (this
service doesn't need to know its own URL). Local development:
```env
LEAD_ROUTING_URL=http://127.0.0.1:8080
```
Production — once this service is deployed, use its real deployed
host:
```env
LEAD_ROUTING_URL=https://<deployed-routing-service-host>
```
Both `Indihomes-chatbot-V1/lead_routing_client.py` and
`Indiihomes-chatbot-phase2/integrations/lead_routing_client.py` treat a
blank `LEAD_ROUTING_URL` as "integration not wired up yet" and silently
skip the call — no error, no log spam — so it's safe to deploy either
chatbot before this service exists.

## How to inspect failed notifications

- **Cosmos-backed** (production): query the `lead-routing-events`
  container directly, e.g. in the Azure Portal's Data Explorer or via
  `az cosmosdb`:
  ```sql
  SELECT * FROM c WHERE ARRAY_CONTAINS(c.notifications, {"status": "failed"}, true)
  ```
  Each document's `notifications[]` array has one entry per project
  code with its own `status` and (for `failed`) `error` string. Phone
  numbers in these documents are always masked
  (`salesPersonNumberMasked`, `leadPhoneLast4`) — see [Privacy /
  logging](#privacy--logging) — re-resolve the real number from Cosmos
  `properties` (by `projectCode`) if you need to manually notify
  someone.
- **Local-file fallback**: read `state/routing_log.json` directly — same
  shape, `requests.<idempotencyKey>.notifications[]`.
- **Programmatic**: `app.repositories.routing_log.get_record(key)` is
  exposed specifically for this kind of diagnostic script — it is
  never called by the service's own request-handling logic.
- Server logs also carry a WARNING-level line for every `not_found` /
  `needs_assignment` project code and an ERROR-level line for every
  WATI send failure, both with the project code and a masked phone.

## How to rotate the shared secret

1. Generate a new secret (see above).
2. Set it as `LEAD_ROUTING_SHARED_SECRET` on **this service first** —
   but the moment you do, both chatbots' existing calls start failing
   `401` until they're updated too, so plan for a short window or:
3. **Zero-downtime alternative**: temporarily accept two secrets by
   editing `app/routes/leads.py`'s `_check_secret()` to compare against
   a set of valid secrets (`{old, new}`) read from two env vars, roll
   out the new secret to both chatbots, confirm they're using it (check
   logs / a few successful `200`/`207` responses), then remove the old
   one from the accepted set and delete the two-secret code.
4. Update `LEAD_ROUTING_SHARED_SECRET` in both `Indihomes-chatbot-V1/.env`
   and `Indiihomes-chatbot-phase2/.env` to match.
5. Confirm with `/health` plus one real (or dry-run) end-to-end request
   from each chatbot before considering the rotation complete.

## Privacy / logging

- `sales_person_number` and the lead's `phone` are masked to the last 4
  digits (`...5443`) **everywhere** this service writes or returns
  data: the Cosmos/local audit record, every log line (including
  dry-run logs and WATI error logs), and **the API response body
  itself** — not just storage. The response is masked too because both
  chatbot callers log response bodies on non-2xx/207 outcomes (see
  `lead_routing_client.py` in each repo); an unmasked API response
  would leak the full number into *their* logs even if this service's
  own logs were clean.
- The **only** place the full, unmasked salesperson number is ever
  used is the one line that builds the actual outbound WATI request
  (`app/services/wati_service.py`) — never assigned to a variable that
  gets logged or persisted.
- Cosmos field names resolved from a document are logged only at
  WARNING level when something is wrong (`needs_assignment`,
  `not_found`); a successful resolution is never logged beyond the
  final masked summary line.
- The WATI API key is never logged. `.env`, Cosmos keys, WATI keys, and
  the shared secret must never be committed — see each repo's
  `.gitignore`.

## Production deployment

Same shape as both chatbot repos' Railway deployment (`Procfile`
included: `web: uvicorn app.main:app --host 0.0.0.0 --port $PORT`).

1. Provision the service on your host of choice (Railway, or any
   container/PaaS host that supports a standard `uvicorn` process).
2. Set every variable in `.env.example` via the host's secret manager /
   environment variable configuration — never a committed `.env`.
3. Provision `lead-routing-events` (see above) and set
   `COSMOS_LOG_CONTAINER=lead-routing-events`.
4. Deploy with `WATI_DRY_RUN=true` first — see [Validating the complete
   flow](#validating-the-complete-flow-before-going-live).
5. Point both chatbots' `LEAD_ROUTING_URL` at this service's real
   deployed URL, with the matching `LEAD_ROUTING_SHARED_SECRET`.
6. Only after every check below passes, flip `WATI_DRY_RUN=false`.

### Rollback instructions

This service is additive — neither chatbot backend's own `/save-lead`
(V1) or `process_lead`/`process_generic_lead` (Phase 2) path depends on
it succeeding; the call is best-effort exactly like every other
side-effect call in both repos (email, CRM push). To roll back:

1. Unset `LEAD_ROUTING_URL` in the chatbot backend(s) — the best-effort
   call becomes a no-op / skip, with nothing else changing.
2. Or scale this service to zero — the chatbot backends' calls will
   time out / fail, and (per the wiring in both repos) that failure is
   caught and logged, never surfaced to the customer or the WATI flow.
3. No data migration is needed either direction —
   `state/routing_log.json` / the `lead-routing-events` container are
   purely additive audit data; deleting or ignoring them doesn't affect
   either chatbot.
4. If a bad deploy needs a full stop mid-incident:
   `WATI_DRY_RUN=true` alone (no redeploy needed, just an env var flip
   + restart) immediately stops all real WATI sends while the service
   keeps resolving/logging normally — useful when the problem is "wrong
   messages going out" rather than "service is down."

## Validating the complete flow before going live

Do **not** enable live WATI sends immediately. Verify, in order:

1. `GET /health` returns `200` and reports `cosmos: configured`,
   `idempotency_backend: cosmos (authoritative...)`, `wati: configured`.
2. `POST /api/v1/leads/save-and-route` with no/wrong
   `X-Lead-Routing-Secret` returns `401`.
3. With `COSMOS_ENDPOINT`/`COSMOS_KEY` unset, the same request returns
   a clean `500` with a configuration message — not a stack trace.
4. With `WATI_DRY_RUN=true`, a real request for a known project (e.g.
   `INV_GW_552`) produces a `[DRY-RUN] would send...` log line with the
   correct property name, salesperson name, and masked phone, and the
   API response shows `status: "sent"`.
5. `INV_GW_552` resolves using the currently configured field names —
   confirm the returned `property_name` and (from logs, masked) phone
   match what's actually in Cosmos for that project.
6. A multi-project request (`project_codes: ["INV_GW_552", "INV_..."]`
   with two different salespeople) routes each to its own salesperson —
   confirm via the dry-run log lines, one per project, each with a
   different masked number.
7. A repeated request with the same `X-Idempotency-Key` does not
   produce a second dry-run log line for a project already marked
   `"sent"`.
8. Two genuinely concurrent requests with the same
   `X-Idempotency-Key` (fire them at the same time, e.g. with `xargs -P`
   or two terminal tabs) produce exactly one dry-run log line, not two.
9. Both chatbot backends' `/save-lead` (V1) and `process_lead` (Phase 2)
   paths successfully call this service — confirm via each chatbot's
   own logs (`[lead_routing_client] ...` in V1, `lead_routing_client`
   logger lines in Phase 2) and this service's own request logs.
10. Housing.com's flow is unaffected — it does not call this endpoint
    at all (see each chatbot repo's claude.md; this integration was
    deliberately not added there).
11. WATI template variables match the approved template's variable
    order exactly (see `wati_templates/salesperson_lead_notification.json`
    and the exact-order test in `tests/test_wati_service.py`).
12. Production logs (grep for the salesperson's or lead's real phone
    number) confirm no full phone number or WATI API key ever appears —
    only masked (`...NNNN`) forms.

Only after every item above passes should `WATI_DRY_RUN=false` be
considered — and even then, start with one real test lead to a real
salesperson who has been told to expect it, before relying on this for
live traffic.

## What's still open before this can go fully live

- [ ] **`COSMOS_KEY`** — no key was available to this automation (see
      [Cosmos DB configuration](#cosmos-db-configuration)). Get a
      read-only/scoped key from whoever manages the Azure account.
- [ ] Pull one redacted real Cosmos document for a project with a known
      salesperson; confirm `salesPerson` / `salesPersonNumber` field
      names (or correct the `.env` values — no code change needed).
- [ ] Confirm the WATI tenant/account salesperson-facing messages
      should actually go out from — this `.env` currently reuses the
      same WATI account (`10195694`) already configured in
      `Indihomes-chatbot-V1` and `Indiihomes-chatbot-phase2`, on the
      assumption there's one shared account; confirm with the team.
- [ ] Submit `wati_templates/salesperson_lead_notification.json` for
      WATI/Meta template approval; once approved, confirm the exact
      approved variable order matches `wati_service.py`'s
      `_build_parameters()` — WATI substitutes positionally, so a
      mismatch here silently scrambles the message rather than erroring.
- [ ] Create the `lead-routing-events` container (see above) and set
      `COSMOS_LOG_CONTAINER` in production.
- [ ] Deploy this service somewhere real and set `LEAD_ROUTING_URL` in
      both chatbot repos' production environment configuration (both
      currently point at `http://127.0.0.1:8080` for local dev only).
- [ ] Run through [Validating the complete flow](#validating-the-complete-flow-before-going-live)
      end to end against real (not mocked) Cosmos and WATI in dry-run
      before ever setting `WATI_DRY_RUN=false`.
