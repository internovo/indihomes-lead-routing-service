# understand.md — Phase 3 (the Lead Routing Service)

> Companion files: `../Indihomes-chatbot-V1/understand.md` (Phase 1) and
> `../Indiihomes-chatbot-phase2/understand.md` (Phase 2). Read those first if
> you haven't — this service is the third leg of the same system, and reuses
> their vocabulary throughout (WATI = mouth/ears, FastAPI = brain, etc.).

## 1. What problem is this solving?

Phase 1 and Phase 2 both end with a customer being qualified and (often)
recommending one or more specific projects. Today, nobody automatically
tells the salesperson who owns that project that a warm lead just
happened. A human has to notice the lead in the CRM, figure out which
project(s) it's about, look up who owns that project, and message them.

Phase 3 automates *that* last hop: **lead reaches its terminal state in
either chatbot → this service resolves each recommended project's
salesperson in Cosmos → sends that salesperson a WhatsApp notification.**

## 2. Where it sits

```
Indihomes-chatbot-V1        Indiihomes-chatbot-phase2
   (Phase 1, direct site)      (Phase 2, Meta Ads / campaigns)
         │                              │
         │  POST /save-lead             │  after a template send + CRM
         │  (customer's own flow ends)  │  update succeeds (property
         │                              │  campaign leads only)
         ▼                              ▼
              POST /api/v1/leads/save-and-route
                (THIS service, indihomes-lead-routing-service)
                         │
          ┌──────────────┼──────────────┐
          ▼                             ▼
   Cosmos DB (indihomes-db/          WATI (sendTemplateMessage,
   properties) - resolve             business-initiated - the
   project_code -> salesperson       salesperson hasn't messaged
                                      the bot, so no session window)
```

Both chatbot backends keep their own Cosmos/WATI credentials for
*their* jobs (search, booking, opening templates). Neither needs the
*salesperson* Cosmos fields or WATI template — that credential and
that template live only here. This is the same reasoning Phase 1 uses
for keeping WATI as "just the mouth and ears": one thing changing
(who gets notified, which template, which Cosmos fields) shouldn't
require redeploying two other services.

## 3. The one call this service exposes

`POST /api/v1/leads/save-and-route` — see `README.md` for the full
contract. The short version: send `project_codes` (an array, even for
one project) plus the same lead fields both chatbots already collect;
get back one `notifications[]` entry per code, each with its own
`status`.

**Why a flat list of per-code statuses, not one overall success/fail?**
Because a real lead can recommend two projects with two *different*
salespeople, and one lookup succeeding while the other fails (unknown
code, missing assignment, WATI timeout) is a completely normal partial
outcome — see the plan's own "Multiple recommendations" note in
section 4. HTTP 207 (Multi-Status) is used for exactly this case.

## 4. The three "why" decisions worth remembering

**Why resolve salesperson data via Cosmos directly, not through the
existing admin backend's HTTP routes?** Every route that returns
`salesPerson`/`salesPersonNumber`-shaped data
(`fetchAdminPaginatedFilteredProjectList`) requires the admin's browser
`auth_token` — a session cookie, not a background-service credential
(see the plan section 2's "Security conclusion"). The public routes
(`fetchProject`, `fetchProjectByName`) omit salesperson fields
entirely. So this service talks to Cosmos directly, with its own
scoped credential, rather than trying to reuse either.

**Why is the idempotency store a local JSON file, not (only) Cosmos?**
Because that's the pattern this codebase already trusts for exactly
this kind of "durable but not high-volume" state —
`Indiihomes-chatbot-phase2/utils/sent_template_store.py` and
`utils/checkpoint.py` do the same read-modify-write-atomically thing
for the same reason (prevent a double-send after a retry). Cosmos
mirroring is available as an *addition* (`COSMOS_LOG_CONTAINER`), not a
replacement — see `app/repositories/routing_log.py`.

**Why is `WATI_DRY_RUN` on by default?** Same reasoning as
`Indihomes-chatbot-V1/crm_service.py`'s `CRM_DRY_RUN`: this service's
one dangerous action is "send a real WhatsApp message to a real
person." Defaulting to logging the payload instead of sending it means
a first deploy, a bad env var, or an untested Cosmos field mapping
can't spam a salesperson before a human has reviewed the dry-run logs.

## 5. What's genuinely unverified (be honest about this)

The implementation plan's section 2 lists `salesPerson` /
`salesPersonNumber` as "confirmed findings" on the properties
container. Nothing in the `indihomes_backend` repo snapshot used to
build this service actually selects those fields anywhere - no route,
no sample/backup JSON export. That doesn't mean the plan is wrong
(production Cosmos data may already have them from a source outside
this repo), but it does mean: pull one real document before trusting
this in production. See `README.md`'s "Field-name assumptions" section
and the `.env` knobs (`COSMOS_SALESPERSON_NAME_FIELD` etc.) that let you
correct this without a code change.

## 6. One sentence, and the next move

**Phase 3 is a thin, credential-isolated microservice that both
chatbots call once their own job is done, resolving each recommended
project's salesperson in Cosmos and notifying them on WhatsApp via an
approved WATI template, with idempotency and dry-run safety borrowed
directly from patterns Phase 1 and Phase 2 already trust.**

**Next move if you want to go deeper:** open
`app/services/lead_router.py` and read `route_lead()` top to bottom -
idempotency lookup, Cosmos resolution, the per-code send loop, and the
200/207/404 status decision all live there, in the order they run.
