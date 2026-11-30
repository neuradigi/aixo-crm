# Templates page refresh — AiSensy-style library, one Meta sync

Client request (2026-11-30): "update our templates page and match the UI with the AiSensy page"
— reference: AiSensy *Manage → Template Messages* (`app.aisensy.com/projects/<id>/manage/template-message`,
screenshot shared by the owner 2026-11-30).

The reference page: search box + **Sync Status** button; status tabs with icons (Explore, All,
Draft, Pending, Approved, …); a chip row with counts under the tabs; a table whose rows are
separate rounded cards on a grey page — columns **Name · Category · Status · Type · Health ·
Created At** and a star.

Owner decisions (2026-11-30):

- **Build** the look + a **Health** column (Meta template quality) + a **Sync Status** button.
  **Defer** Star / favourites and the Explore gallery.
- **Status tabs on top, channel chips with counts underneath** (we are multi-channel; AiSensy is
  WhatsApp-only).
- **Lean columns**: one merged Status; Created by / Approved by / Updated / version leave the list
  (the editor shows them).

> **Revised 2026-11-30** after the Part C gate (Attacker · Architect · Absence). Owner accepted:
> fix the WABA-claim hole first in this track · **one** Meta sync used by every path (button does
> the full sync; hourly refresh) · defer the legacy WhatsApp templates page · live email / SMS /
> push rows read **PUBLISHED**. All correctness fixes from the reviews are folded in below.
> Reviewer points not taken are under *Disagreements*.

## What exists today

| Concept | Shape | Cite |
|---|---|---|
| List page | Channel tabs (+ counts), search, Meta-status / active / sort selects, "Show archived"; table Name · Channel(filter) · Status(filter) · External · Created by · Approved by · Updated · v · ⋯; inline archive modal; 15 s silent poll (list only) while a row is pending/paused | [`templates.page.html`](../../APP/src/app/features/user/core/templates/templates.page.html), [`templates.page.ts`](../../APP/src/app/features/user/core/templates/templates.page.ts) |
| Two status axes | `internal_status` draft · in_review · approved (legacy, no longer produced) · published · archived; `external_status` n_a · pending · approved · rejected · paused. Independent — published + pending/rejected/paused all occur; draft + pending possible | [`templates/models.py:56-83`](../../API/src/app/core/templates/models.py#L56), [`workflow.py`](../../API/src/app/core/templates/workflow.py) |
| Sending rule | WhatsApp: `published` + `is_active` + external `approved`; others: `published` + `is_active` | [`template_send_service.py:109`](../../API/src/app/core/conversations/template_send_service.py#L109) |
| List / counts API | `GET /templates` filters ANDed (a tab spanning both axes can't be expressed); LEFT JOINs `tbl_whatsapp_templates` but returns `whatsapp = null`. `GET /counts` → `{channel: n}` only | [`router.py:152,237`](../../API/src/app/core/templates/router.py#L152), [`data_access.py:139,296`](../../API/src/app/core/templates/data_access.py#L139) |
| WA extension row | `tbl_whatsapp_templates`: category, header_type, status (Meta raw), submission_status, meta_template_id, rejection_reason, last_synced_at, message_template_id FK (CASCADE). **No template quality** | [`integrations/whatsapp/models.py:218`](../../API/src/app/core/integrations/whatsapp/models.py#L218) |
| **Four paths write Meta's template status, differently** | (a) status webhook `apply_template_status_update` — submission_status + external_status, notifies, no review row; (b) per-template sync `sync_external_status` — external_status only, **review row every run**, Meta error → 500; (c) 2-min Celery sweep → (b) for pending/paused rows; (d) Settings *Sync templates* `sync_templates` — raw status only on linked rows, imports/links, **hard-deletes WA rows not on Meta (incl. local drafts never submitted)**. Two separate Meta-status maps | [`templates_service.py:65-99,976`](../../API/src/app/core/integrations/whatsapp/templates_service.py#L976), [`sync.py:86,98`](../../API/src/app/core/templates/sync.py#L98), [`tasks.py:59`](../../API/src/app/core/templates/tasks.py#L59), [`whatsapp/templates.py:140`](../../API/src/app/core/integrations/whatsapp/templates.py#L140) |
| Meta pager | `_fetch_all_templates`: follows `paging.next` with no host check / page cap / deadline; raises `WhatsAppNotConnected` for both "not connected" and "Meta failed"; no `rejected_reason` / `quality_score` | [`whatsapp/templates.py:92`](../../API/src/app/core/integrations/whatsapp/templates.py#L92) |
| Webhook | `_handle_whatsapp_webhook`: phone-quality and template-status branches each route by WABA id, verify, read only `entry[0].changes[0]`; `message_template_quality_update` falls through to a 400 | [`conversations/router.py:1346`](../../API/src/app/core/conversations/router.py#L1346) |
| WABA routing | Manual connect checks only `phone_id` with Meta; `waba_id` stored as typed. `find_org_by_waba_id` picks the latest live claim (`LIMIT 1`) — **any org can claim another's WABA**. Embedded Signup does verify (`get_waba` + `list_phone_numbers`) | [`connect.py:232,622`](../../API/src/app/core/integrations/whatsapp/connect.py#L622), [`embedded_signup.py:165`](../../API/src/app/core/integrations/whatsapp/embedded_signup.py#L165) |
| Quality type | `WhatsAppQualityRating = Literal["GREEN","YELLOW","RED","UNKNOWN"]` (phone quality) | [`whatsapp/schemas.py:293`](../../API/src/app/core/integrations/whatsapp/schemas.py#L293) |
| Rate limit | `acquire_cooldown(key, ttl)` (Redis `SET NX PX`, per-process fallback), `is_on_cooldown`; no release / remaining-TTL helper | [`shared/rate_limit_shared.py:112`](../../API/src/app/shared/rate_limit_shared.py#L112) |
| Editor metadata | Created by, Approved/Rejected by, Meta status + reason banner. Version only in the Versions drawer; "updated" only when last editor ≠ creator | [`template-editor.page.html:292-331`](../../APP/src/app/features/user/core/templates/editor/template-editor.page.html#L292) |
| Design system | `.btn*`, `.input`, `.chip/.chip-active`, `.status-success/-warning/-danger/-neutral`; `app-page-header`, `app-empty-state`, `ConfirmDialogService.ask`; tablist (`staff.page.html:108`); fixed-position row menu (`workflows.page.html:683`); `UrlFilterStateDirective` | [`styles/aixo-components.scss`](../../APP/src/styles/aixo-components.scss), [`url-filter-state.directive.ts`](../../APP/src/app/features/user/core/shared/directives/url-filter-state.directive.ts) |
| Legacy page | `/user/whatsapp/templates` — unlinked, "kept for one release", only home of per-template performance stats | [`whatsapp-templates.page.html`](../../APP/src/app/features/user/core/whatsapp/templates/whatsapp-templates.page.html) |

## Decisions

1. **WABA ownership first.** Manual connect verifies with the supplied token that the WABA exists
   and that `phone_id` is one of its numbers (the Embedded Signup check), validates `waba_id` /
   `phone_id` as digits and `api_version` as `v<maj>.<min>`, and refuses a WABA another org holds
   live (409 `waba_already_connected`; same org reconnecting is fine). `find_org_by_waba_id`
   returns nothing when more than one org holds a WABA live (logged by id), so no webhook is
   routed on an ambiguous claim. Uniqueness spans two tables, so it is a service check, not an
   index; the step report carries SQL to find existing duplicates before deploy.

2. **One merged status — `display_status` — a `hybrid_property` on `MessageTemplate`.** First
   matching rule wins:

   | # | Condition | `display_status` | Label |
   |---|---|---|---|
   | 1 | internal `archived` | `archived` | ARCHIVED |
   | 2 | external `rejected` | `rejected` | REJECTED |
   | 3 | external `paused` | `paused` | PAUSED |
   | 4 | external `pending` | `pending` | PENDING |
   | 5 | internal `in_review` | `in_review` | IN REVIEW |
   | 6 | internal `draft` or legacy `approved` | `draft` | DRAFT |
   | 7 | `published`, WhatsApp, external `approved` | `approved` | APPROVED |
   | 8 | `published`, WhatsApp, external `n_a` | `not_submitted` | NOT SUBMITTED |
   | 9 | `published`, other channel | `approved` | **PUBLISHED** (owner) |

   The Python side reads the live attributes, so every `TemplateRead` is current, even right
   after a transition in the same request (sessions run `expire_on_commit=False`, so a
   load-time `column_property` would return the old status there). The SQL side is the same
   rules as a `CASE`, for the list filter and the counts. Both sit side by side in `models.py`,
   and a test pins both to this table for every combination. Output only, never in
   create/update schemas. `approved` means "can be sent on this channel". SMS DLT registration
   is not folded in. *(Revised in Step 2 from `column_property` for that staleness.)*

3. **Tabs.** All (everything but archived) · Draft (`draft` + `not_submitted`) · In review ·
   Pending · Approved · Rejected · Paused · Archived, each with a registered lucide icon (`list`,
   `pencil`, `eye`, `clock`, `check-circle-2`, `x-circle`, `pause-circle`, `archive`); no counts on
   tabs (as AiSensy). Tablist pattern from `staff.page.html:108`.

4. **List + counts API.** `GET /templates` gains `display_status[]`; `GET /templates/counts` gains
   `display_status[]` and `q`. One DAL filter builder feeds both. Without the new params both behave
   as today. List rows fill `whatsapp` (incl. `quality_score`) from the row the page query already
   joins; the join gains `WhatsAppTemplate.org_id == MessageTemplate.org_id`.

5. **Channel chips** under the tabs: *All N* · WhatsApp · Email · SMS · Push (Messenger /
   Instagram when their count > 0 **or selected**). Counts follow tab + search. `.chip` /
   `.chip-active` + mono count (`todays-followups.component.html:34`).

6. **Columns:** Name · Channel · Category · Status · Type · Health · Created at · ⋯.
   - **Category** — WhatsApp: Meta's category from the extension; other channels or no extension
     row: our `category`. Uppercase.
   - **Status** — coloured uppercase text: approved/published green, pending / in review amber,
     rejected red (existing Meta-reason tooltip kept), paused orange, draft / not submitted /
     archived muted; muted "Inactive" tag when `is_active` is false. `app-template-status-badge`
     gains a `displayStatus` input (+ channel for the PUBLISHED label); editor pills unchanged.
   - **Type** — WhatsApp `header_type` uppercased, `TEXT` when none or no extension row; email
     `HTML` when `body_html` else `TEXT`; others `TEXT`.
   - **Health** — Decision 8.
   - **Created at** — date; **Name** / **Created at** headers sort; default newest first.
   - **⋯** — Duplicate · Archive; fixed-position menu (`workflows.page.html:683`); Archive confirms
     via `ConfirmDialogService.ask({danger: true})`.
   - Rows are separate `rounded-xl` cards with an 8 px gap on `bg-surface-2`; bare uppercase 11 px
     header. Phone: stacked row cards, scrolling tabs, wrapping chips.
   - Tab, chip, search, sort and page live in the URL via `UrlFilterStateDirective`.

7. **Removed from the list:** External, Created by, Approved by, Updated, version, column filters,
   Meta-status / active / sort selects, "Show archived" (→ Archived tab), "Needs approval" chip
   (→ In review tab). The editor gains **version** and an always-visible **last updated**.

8. **Health = Meta template quality.** The template API returns
   `quality_score: {"score": "GREEN|YELLOW|RED|UNKNOWN", "date": <unix>}`; the
   `message_template_quality_update` webhook sends `previous_quality_score`, `new_quality_score`,
   numeric `message_template_id`, name, language; WABA id in `entry[].id`, event time in
   `entry[].time`. Sources: [template quality](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/template-quality),
   [webhook reference](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/message_template_quality_update).
   - New nullable `tbl_whatsapp_templates.quality_score` (`String(16)`) + `quality_updated_at`
     (timestamptz). Only the four values are stored. **Newer wins**: a score whose time
     (`score.date` / `entry.time`) is not after `quality_updated_at` is ignored.
   - Cleared whenever `meta_template_id` is set or changes (new submission) and by
     `prepare_resubmit`.
   - Shown only for WhatsApp rows with display status `approved` / `paused`: High
     (`.status-success`), Medium (`.status-warning`), Low (`.status-danger`); `UNKNOWN`/null → `—`
     ("Meta hasn't rated this template yet"). Tooltip shows "as of <quality_updated_at>".

9. **One Meta sync.** A new `integrations/whatsapp/template_sync_service.py` owns
   `apply_meta_snapshot(session, org_id, integration, items, *, mode, actor_id, observed_at)`.
   `items` are Meta template objects (from a webhook event, a single-template GET or the WABA
   list). **Every path uses it**: status webhook, quality webhook, per-template sync, the 2-min
   sweep, the new hourly refresh, Settings *Sync templates*, and the Sync Status button.
   - **One Meta-status map** (constants in the WhatsApp module) → `submission_status` + central
     `external_status`; the old three maps go.
   - **One matching rule**: `meta_template_id`, then `(name, language)` within the org's
     integration. Explicit `org_id` on every read/write.
   - **Batched**: one read of WA rows by id/key set, one read of linked central rows, both
     `FOR UPDATE` in id order; in-memory writes flushed together; the caller commits once. No SQL
     in `templates_service.py` (pin-test exception list).
   - **What it writes**: WA row status / submission_status / rejection_reason / category /
     quality; central `external_status`; central `category` from Meta's
     (`META_CATEGORY_TO_LIBRARY`, now in `whatsapp/constants.py`) **only when Meta
     re-categorises** — the operator's own choice (e.g. `service`) stands otherwise.
   - **Guards**: the row locks make concurrent writers take turns, then an observation older than
     the row's `last_synced_at` changes no status (a slower writer can't undo a newer one);
     archived central rows get WA-row data only (no status change, no alert); a linked central
     row at `n_a` (reset for resubmit) keeps `n_a`.
   - **No review rows** from syncing (they hid "Approved by"); attribution goes to one audit event
     per run with `actor_id` and the counts.
   - **After commit**: one rejected/paused alert per template, or **one digest** when a run moves
     more than one template; nothing when the commit fails.
   - **Full sync** (`whatsapp/templates.sync_templates` — Settings + button) also refreshes WA
     row content, adds Meta-only templates, imports / links / clears via the existing
     `reconcile_whatsapp_library`, and **never deletes WA rows without a
     `meta_template_id`** (local drafts); it calls `apply_meta_snapshot` for status /
     category / quality. Webhooks and polling call `apply_meta_snapshot` alone, touching
     matched rows only. *(Implemented as two callers instead of a `mode` flag.)*

10. **Meta fetcher.** `fetch_waba_templates` replaces `_fetch_all_templates`: fields
    `name,language,category,status,components,id,rejected_reason,quality_score`; follows
    `paging.next` only on `graph.facebook.com`; ≤ 50 pages and a 60 s overall deadline; raises
    `WhatsAppNotConnected` (no config / token) or `MetaUnavailable` (HTTP error, bad shape,
    deadline) — callers map them to 409 / 502 with fixed messages (Meta's text is logged, not
    returned). Fetch everything before writing anything.

11. **Sync Status button → `POST /templates/sync-external`** (collection route).
    `templates.submit_external`, server-side. Per-org lock (Redis key, TTL 120 s, released in
    `finally`) + 30 s cooldown set **only after success**; 429 body carries `retry_after_seconds`
    (CORS hides `Retry-After`). Runs the full sync (`sync_templates`). Returns
    `{checked, status_changed, quality_changed, imported, cleared}`. Shown to holders when the org
    has ≥ 1 WhatsApp template (unfiltered count) — 409 tells them to connect WhatsApp.
    Per-row `POST /{id}/sync-external` gets a 10 s per-template cooldown and the same 502 mapping.

12. **Background.** The 2-min sweep keeps polling only pending/paused templates (per-template GET
    incl. `quality_score`) and applies through `apply_meta_snapshot`. A new **hourly** beat
    `templates-meta-refresh` runs fetcher + `apply_meta_snapshot` for every org with a connected WhatsApp
    integration, so Health and status stay current on approved templates even without webhooks.

13. **Webhook dispatcher.** `integrations/whatsapp/webhook_service.py` handles
    `whatsapp_business_account` fields `message_template_status_update`,
    `message_template_quality_update` and `phone_number_quality_update` (existing branches move
    here); `conversations/router.py` only delegates. Signature checked **before any read**
    (platform secret); with per-org secrets, each entry is verified against its own org and
    skipped otherwise. Every entry is routed to its own org; every change is dispatched by its
    `field`; at most 1000 changes per payload. Unknown WABA / template → 200 no-op logged by id.
    Status and quality events go through `apply_meta_snapshot`. Ops: subscribe the
    Meta app to `message_template_quality_update` (Step 6 report gives the check).

14. **Benchmarks.** Reference is AiSensy's page (owner screenshot). Meta facts sourced above.
    Wati / Interakt / Respond.io show template quality and pull Meta-made templates from the
    templates page — **unsourced**. HubSpot / Zoho / Pipedrive keep "last modified" and folders on
    template lists — **unsourced**; we drop Updated by owner choice. Deliberate differences from
    AiSensy: Channel column + chips, In review tab, ⋯ menu, NOT SUBMITTED and PUBLISHED labels; no
    star, Explore or AI-assistant button.

### Disagreements (reviewer points not taken)

- *Removing Updated exceeds the owner's choice* — the owner's question listed Updated among the
  columns to drop.
- *Add a Language column* — AiSensy shows none; kept lean. Follow-up below.
- *Postgres generated column for the status* — a rule change would need a migration;
  the `hybrid_property` keeps both sides in one place without one.
- *Submit-to-Meta skips internal review* — real, outside this page's work; listed under Noticed.
- *Cap the webhook body size* — the body is read by the shared conversations webhook (messages
  too); listed under Noticed rather than changed here.

### Deferred (named follow-ups)

- Star / favourites; Explore starter gallery (owner).
- Retire `/user/whatsapp/templates` and move its performance card into the editor (owner).
- Send pickers (automations, campaigns, auto-send, inbox, workflows) filter by
  `display_status=approved&is_active=true` instead of their own copies of the sending rule.
- Language column / filter; "used in" list on the archive confirm; alert when quality drops to Low.
- Folding SMS DLT registration into `display_status`.

### Layering pin-test (owner, 2026-11-30)

`tests/test_layered_architecture_convention.py` already fails on `dev`: 315 violations in 77
files across 26 modules. This track cleared the ones in code it rewrote — `templates/sync.py`
(8, Step 5, now `sync_service.py`), `templates/tasks.py` (2, Step 5), `templates/service.py`
(1, Step 2), `templates/router.py` (1, Step 2) and `conversations/router.py` (1, Step 6) — and
added none: 302 after Step 8. The rest, including the five in `templates/service.py`'s WhatsApp
extension write paths (not touched here) and the email, automation, workflows and AI-assistant
modules, is a separate cleanup track.

### Noticed, not fixed here (pre-existing)

- `sms_extension.get_dlt_metadata` imports `data_access.sms_dlt`, which does not exist.
- `submit_external` does not check `internal_status` (an unreviewed or archived template can be
  sent to Meta).
- `q` search does not escape `%` / `_`.
- The conversations webhook parses a body of any size.

## Cases

- **Org B types org A's WABA id** → connect refuses (Meta says the phone isn't in that WABA, or A
  holds it live). **Two orgs already share a WABA** → webhooks for it route to neither until
  resolved; the step report lists them.
- **Two users click Sync** → the lock lets one run; the other gets 429 with seconds left. **Run
  fails** → lock released, no cooldown, retry allowed.
- **Button run overlaps the sweep or a webhook** → compare-and-set on `last_synced_at`; the older
  observation is dropped; alerts fire only for writes that landed.
- **A resets a rejected template for resubmit, B clicks Sync** → central stays `n_a`; no alert;
  quality cleared.
- **Template re-approved after resubmit** → quality was cleared at submission; Health shows `—`
  until Meta rates it; hourly refresh picks it up.
- **Meta fails on page 3** → 502 fixed message, nothing written, no cooldown.
- **Template deleted in WhatsApp Manager** → full sync clears its link (`reconcile` clear); local
  drafts never deleted. **Template only in Meta** → full sync imports it.
- **Meta re-categorises a template** → next sync writes Meta's category and our derived category.
- **50 templates rejected in one run** → one digest alert.
- **Mixed-WABA webhook payload** → each entry applied in its own org; a foreign entry failing
  per-org verification is skipped. **Replayed old quality event** → older than
  `quality_updated_at` → ignored.
- **Archived template changes at Meta** → WA row updated, no status change, no alert.
- **Chip count vs list** → same filter builder; poll refreshes both; stale count responses dropped;
  page index clamped when the total shrinks.
- **Employee (templates.read)** → sees statuses and Health; no New template, Sync or ⋯; server
  refuses the sync endpoints.
- **WhatsApp template with no extension row** → Category from ours, Type TEXT, Health `—`.
- **Legacy internal `approved`** → Draft tab. **draft + pending** → PENDING.
- **Large library** → ≤ 50 pages × 200; batched reads; one commit.
- **Phone width** → stacked cards, scrolling tabs, wrapping chips; no horizontal page scroll.

## Tests (named before the code)

- **Step 1** — manual connect with a WABA whose numbers don't include `phone_id` → 422; a WABA
  another org holds live → 409; same org reconnect → OK; non-digit `waba_id` → 422;
  `find_org_by_waba_id` with two live claims → None.
- **Step 2** — every channel-kind × internal × external combination yields the table's
  `display_status` (DB-evaluated); `?display_status=draft&display_status=not_submitted` returns
  exactly those rows; `/counts?display_status=approved&q=x` equals the list total per channel;
  without new params both return today's results; list rows carry `whatsapp` with no extra query;
  another org's WA row never joins.
- **Step 3** — migration up + down; `prepare_resubmit` and a new submission clear the score;
  `quality_score` is not accepted by `WhatsAppExtensionPayload`; list + GET expose it.
- **Step 4** — `apply_meta_snapshot`: APPROVED→REJECTED sets submission_status, external_status,
  reason, one alert, no review row; quality object stored with its date; older quality ignored;
  `"PURPLE"` not stored; archived row → no status change, no alert; `n_a` linked row stays `n_a`;
  compare-and-set drops an older observation; Meta MARKETING re-categorisation updates our
  category; 3 changes → one digest; query count constant in the number of items; status webhook
  path still passes its existing tests.
- **Step 5** — per-template sync writes no review row; second call within 10 s → 429; Meta error →
  502 fixed message; sweep polls pending/paused only and applies through the shared function.
- **Step 6** — quality webhook (numeric id) stores the score; bad signature → 403, nothing read;
  two entries for two orgs land in their own orgs; 1001 changes → first 1000; unknown WABA → 200;
  status + phone-quality events still work.
- **Step 7** — fetcher refuses a non-Graph `paging.next`, stops at 50 pages, raises
  `MetaUnavailable` on HTTP 500; Settings sync keeps a local draft WA row with no Meta id;
  refreshes linked rows' external status; 502 vs 409 mapping.
- **Step 8** — Employee → 403; concurrent call → 429 with `retry_after_seconds`; failed run leaves
  no cooldown; full run imports, clears and updates; hourly task visits only connected orgs.
- **Step 9** — tab click sends its `display_status` list; chip sends one channel; counts follow
  tab + search and stale responses are dropped; URL round-trips tab / chip / search / page; Sync
  spinner, toast, 429 message; Sync hidden without permission or WhatsApp templates; arrow keys
  move tabs.
- **Step 10** — each status renders its label/colour (PUBLISHED for email); rejected tooltip;
  Health only on approved/paused WhatsApp rows; Type/Category fallbacks; header sort; archive via
  `ConfirmDialogService`; empty state per tab; page clamps after archive.
- **Step 11** — editor shows `v{n}` and "Updated <date>" when the creator made the last edit.

## Steps

| # | Step | Layer | Files (approx.) |
|---|---|---|---|
| 1 | [WABA ownership at connect + routing](step-01-waba-ownership.md) | API | `whatsapp/connect.py`, `whatsapp/schemas.py`, `whatsapp/data_access.py`, tests |
| 2 | [`display_status` + list/counts filters](step-02-display-status.md) | API | `templates/models.py`, `data_access.py`, `service.py`, `schemas.py`, `router.py`, tests |
| 3 | [Quality columns](step-03-quality-columns.md) | API | migration 0249, `whatsapp/models.py`, `templates/schemas.py`, `templates/service.py`, `templates/sync.py`, `whatsapp/templates_service.py`, tests |
| 4 | [One apply function + status webhook on it](step-04-apply-meta-snapshot.md) | API | `whatsapp/template_sync_service.py`, `whatsapp/constants.py`, `whatsapp/data_access.py`, `templates/data_access.py`, `whatsapp/templates_service.py`, tests |
| 5 | [Polling on the apply function](step-05-polling-on-apply.md) | API | `templates/sync.py`, `templates/tasks.py`, `templates/router.py`, tests |
| 6 | [Webhook dispatcher + quality webhook](step-06-webhook-dispatcher.md) | API | `whatsapp/webhook_service.py`, `conversations/router.py`, tests |
| 7 | [Hardened fetcher + Settings sync on apply](step-07-fetcher-settings-sync.md) | API | `whatsapp/templates.py`, `whatsapp/router.py`, `whatsapp/template_sync_service.py`, tests |
| 8 | [Sync Status endpoint + hourly refresh](step-08-sync-status-endpoint.md) | API | `templates/router.py`, `templates/service.py`, `shared/rate_limit_shared.py`, `templates/tasks.py`, `celery_config.py`, tests |
| 9 | [Page top: header, search, Sync, tabs, chips](step-09-page-top.md) | APP | `templates.page.html/.ts`, `templates-api.service.ts`, spec |
| 10 | [Card rows, columns, menu, confirm](step-10-card-rows.md) | APP | `templates.page.html/.ts`, `template-status-badge.component.*`, spec |
| 11 | [Editor version + updated date](step-11-editor-metadata.md) | APP | `template-editor.page.html/.ts` |

Order: 1 before 6 (routing). 3 before 4 (columns). 4 before 5, 6, 7. 7 before 8 (fetcher).
2 and 8 before 9. 3 before 10.
