# Workflow sequences — multi-day sends that actually send, stop when they should, at the right time

> **On hold (owner, 2026-12-01).** `tasks/workflow-builder-contract` goes first. When this track resumes, re-check its Wait migration, seed removals / upgrades, run subject and stop-event decisions against that track's D2, D10, D16, D17.


Owner request (2026-12-01): the seeded **"New Customer Welcome (5-touch over 30 days)"** workflow
should really send its day 1 / 3 / 7 / 30 messages; a sequence must **stop for a person when their
lead is closed** (won or lost); messages should go **at a chosen time of day** (e.g. 10 AM) or on a
fixed date; and the seeded sequences should work out of the box.

Owner decisions (2026-12-01, in conversation):
- Seeded sequences are **all email by default** (seeded email templates, one-click activate). Owners
  switch any step to WhatsApp once Meta approves their own templates — WhatsApp templates cannot be
  seeded ready-to-use.
- Stop rules are **per lead**, not per person: Ravi has leads for Flat A and Villa B; Flat A lost
  stops only Flat A's sequences. Plus **stop on reply**.
- Seeds stay **Draft**; existing orgs get the new seeds only where the old placeholder was never touched.
- The **cron expression** option confuses users — hide it.

## What exists today

| Concept | Shape | Cite |
|---|---|---|
| Run engine | `start_run` inserts `pending` run at the trigger node + enqueues `process_step`; `process_step` locks `FOR UPDATE SKIP LOCKED`, flips to `running`, **commits (lock released)**, runs the node, `_advance`s | [`engine.py:186-382`](../../API/src/app/core/workflows/engine.py#L186) |
| Wait parking | `_advance` parks on arrival at a wait node: `next_step_at = now + delay_seconds`, `status=pending`. Missing delay → silent **60 s** default | [`engine.py:543-571`](../../API/src/app/core/workflows/engine.py#L543) |
| Resume sweep | Celery beat every 60 s: `resume_after_wait` dispatches `pending` runs with `next_step_at <= now` (limit 200), then schedules, then the orphan reaper | [`tasks.py:85-130`](../../API/src/app/core/workflows/tasks.py#L85), [`celery_config.py:202`](../../API/src/celery/celery_config.py#L202) |
| **Orphan reaper (bug A)** | Errors **every `pending` run whose `started_at` is > 1 h old** — including runs parked on a wait. Any wait > ~1 h kills the run | [`service.py:1872`](../../API/src/app/core/workflows/service.py#L1872), [`data_access.py:1371-1396`](../../API/src/app/core/workflows/data_access.py#L1371) |
| Duplicate dispatch | `process_step` only refuses terminal runs. A stale second dispatch re-runs a `running` node, or runs a parked wait node early (skips the wait) | [`engine.py:260-284`](../../API/src/app/core/workflows/engine.py#L260) |
| **Quiet-hours defer (bug B)** | Send gate returns `Defer`, handler sets `next_step_at` and returns a skip; engine then `_advance`s past the send and clears `next_step_at` → **message dropped** | [`send.py:106-150`](../../API/src/app/core/workflows/actions/send.py#L106), [`engine.py:375`](../../API/src/app/core/workflows/engine.py#L375) |
| Send category | Node `config.category` defaults to `"marketing"` for every workflow (incl. transactional presets like appointment reminders); docstring says it should follow the workflow flag | [`send.py:68-104`](../../API/src/app/core/workflows/actions/send.py#L68) |
| Quiet hours | Org settings, default on 21:00–09:00 Asia/Kolkata; transactional bypass default on | [`compliance.py:115-150`](../../API/src/app/core/workflows/compliance.py#L115) |
| **Wait editor (bug E)** | Writes `delay_seconds` only when amount/unit is edited; a new wait node is saved with `{label}` only → engine waits 60 s while the UI said "1 hour" | [`wait-editor.component.ts`](../../APP/src/app/features/user/core/workflows/canvas/editors/wait-editor.component.ts), [`canvas-state.service.ts:222-241`](../../APP/src/app/features/user/core/workflows/canvas/canvas-state.service.ts#L222) |
| Graph validator | Wait checks only cover `flow.wait` / `flow.wait_for_event`; the UI writes `flow_control.wait` / `flow_control.wait_for_event`, so UI waits are never validated | [`graph.py:69`](../../API/src/app/core/workflows/graph.py#L69), [`graph.py:197-207`](../../API/src/app/core/workflows/graph.py#L197) |
| **Schedule modal (G)** | Kinds incl. "Advanced (cron expression)"; `defaultTimezone` input never bound by the canvas page → always **UTC** | [`schedule-config-modal.component.ts:66-71,148`](../../APP/src/app/features/user/core/workflows/canvas/schedule-config-modal.component.ts#L66), [`workflow-canvas.page.html:904`](../../APP/src/app/features/user/core/workflows/canvas/workflow-canvas.page.html#L904) |
| Schedules | Fire the whole workflow with no contact (or one fixed contact); a contact send then skips `recipient_not_found`; 20 empty fires deactivate | [`send.py:255-266`](../../API/src/app/core/workflows/actions/send.py#L255) |
| Early stop | Only: workflow **archived** (checked per step), marketing opt-out (checked per send), `lifecycle.remove_from_workflow` node. **Pause does not hold in-flight runs** (documented: "existing runs continue") | [`engine.py:301`](../../API/src/app/core/workflows/engine.py#L301), [`models.py:42-56`](../../API/src/app/core/workflows/models.py#L42), [`actions/lifecycle.py:294`](../../API/src/app/core/workflows/actions/lifecycle.py#L294) |
| Run ↔ lead | Run stores `contact_id` only; lead id lives in the `trigger_payload` snapshot; handler context sees the **enrolment-time** lead, so an If/else on `lead.status` cannot see a later close | [`engine.py:434-482`](../../API/src/app/core/workflows/engine.py#L434) |
| Run statuses | `pending · running · completed · paused · canceled · errored` — `paused` exists but is unused | [`models.py:68-76`](../../API/src/app/core/workflows/models.py#L68) |
| Event intake | One wildcard bus subscriber `_on_event` sees every event (`org_id`, `contact_id`, payload) and enrols matching workflows | [`trigger_handlers.py:68-190`](../../API/src/app/core/workflows/trigger_handlers.py#L68) |
| Lead events | `lead.status_changed` on every stage move; `lead.converted` (won) / `lead.lost` on terminal moves; top-level `lead_id` + `contact_id` | [`leads/service.py:1186-1257`](../../API/src/app/core/leads/service.py#L1186) |
| Invoice events | `invoice.sent`, `invoice.paid` (top-level `invoice_id`, `contact_id`; invoices have no lead); daily `invoice.overdue_7d`. `overdue_14d/30d` are catalogued but **never published** | [`billing/service.py:398-473`](../../API/src/app/core/billing/service.py#L398), [`billing/tasks.py`](../../API/src/app/core/billing/tasks.py) |
| Reply events | `whatsapp.message_received`, `email.message_received` carry `contact_id`; the follow-up auto-send track already cancels on them | [`leads/auto_send/subscribers.py`](../../API/src/app/core/leads/auto_send/subscribers.py) |
| Daily scans | `contact.birthday`, `lead.stale_30d` published daily 03:30 UTC | [`automation/scheduler.py`](../../API/src/app/core/automation/scheduler.py), [`celery_config.py:183`](../../API/src/celery/celery_config.py#L183) |
| Never published | `quote.*` (no quotes module exists), `walk_in.registered`, `lead.stage_changed` | `grep` — only the catalog + gallery reference them |
| Gallery seeds | 15 entries; **14 are placeholder graphs** (trigger → sends → goal, no waits, no templates). Seeded into every org as drafts; Deal Won Alert + Daily Digest seeded **active** (every run skips: no Slack webhook / no template) and Daily Digest fires on **every `lead.updated`** | [`templates_gallery.py:94-166`](../../API/src/app/core/workflows/templates_gallery.py#L94), [`seeds.py:63-157`](../../API/src/app/core/workflows/seeds.py#L63) |
| Preset workflows | Active single-step sends incl. Lead Confirmation (`lead.created`), Invoice Paid, Invoice Overdue 7d, Contact Birthday, Lead Stale 30d | [`seeds.py:221-370`](../../API/src/app/core/workflows/seeds.py#L221) |
| Org timezone | `tbl_organizations.timezone`; FE reads it via settings API | [`tenants/models.py:46`](../../API/src/app/core/tenants/models.py#L46), [`settings-api.service.ts:23`](../../APP/src/app/features/user/core/settings/settings-api.service.ts#L23) |
| Contact merge | Already repoints `workflow_runs.contact_id` to the survivor | [`contacts/data_access.py:586-609`](../../API/src/app/core/contacts/data_access.py#L586) |
| Public ingest | Publishes only `custom.<key>`; core prefixes reserved | [`custom_events/service.py:70-80`](../../API/src/app/core/custom_events/service.py#L70) |

## What this track does

**A — Runs survive long waits; one worker per hop.** Every `pending` run carries `next_step_at`
= when it is due (`start_run` and normal hops set it to *now*; waits set the future time). The node
is claimed by compare-and-set `pending → running WHERE next_step_at <= now` — the only way a node
executes — so duplicate dispatches are harmless and a wait can never be run early. The 60 s sweep
re-dispatches anything due, which also heals lost Celery messages, so the **pending reaper is
removed**. A new reaper errors runs stuck in `running` > 15 min as `interrupted` (never retried —
at-most-once, matching follow-up-auto-send). Legacy pending rows with `next_step_at IS NULL` are
treated as due.

**B — Quiet hours hold, never drop.** `ActionResult` gains `defer_until`. The engine keeps the run on
the same node (`pending`, `next_step_at = defer_until`), records the step as `deferred_quiet_hours`,
and does not advance; at resume the send re-runs the full gate. Send-node category defaults to the
**workflow's `is_marketing` flag** (`marketing` / `transactional`); an explicit node `category`
still wins.

**E — Wait steps save what they show.** New wait nodes start with `{amount: 1, unit: 'hours',
delay_seconds: 3600}`. The validator covers both type spellings and checks the right key per type
(`delay_seconds` for wait, `max_wait_seconds` for wait-for-event), max 30 days. A data migration
sets `delay_seconds = 3600` on saved `flow_control.wait` nodes that lack it (what the editor showed).

**G — Schedule modal.** Default timezone = org timezone. "Advanced (cron)" removed from the kind list
for new schedules (still shown when editing an existing cron schedule). Subtitle: "Runs this workflow
on its own at set times — not once per customer. To message each customer on their own timeline,
use a trigger with Wait steps."

**F — Wait modes** (config `mode`; absent = `duration`, back-compatible):

| Mode | Config | Resume time |
|---|---|---|
| `duration` | `amount`, `unit`, `delay_seconds` | now + delay (today) |
| `days_at_time` | `days` 0–30, `at_time` `HH:MM`, optional `weekdays` (ISO 1–7) | local date(now) + `days`, at `at_time`, in **org timezone**; if that is ≤ now → next day; rolled forward to the next allowed weekday |
| `until` | `until_local` `YYYY-MM-DDTHH:MM` | that moment in org timezone; already passed at runtime → continue now. Save rejects past or > 365 days ahead |

One pure helper `wait_timing.compute_resume_at(config, now, tz)` (no DB, `zoneinfo`; DST gap →
shifted forward, overlap → first occurrence). The engine reads the org timezone once per park.
Wait editor: a mode picker plus the fields above, using the current design components.

**D — "Stop when" + pause holds.**
- `tbl_workflows.stop_events` JSONB list, server-validated against a fixed allowlist: `lead.converted`
  (won), `lead.lost`, `lead.status_changed` (lead worked), `whatsapp.message_received` +
  `email.message_received` (replied), `invoice.paid`, `contact.unsubscribed`. Write permission =
  existing workflow edit permission.
- `tbl_workflow_runs.subject_type` + `subject_id` (`lead` / `invoice`), taken at `start_run` from the
  trigger envelope's `lead_id` / `invoice_id`; `stop_reason` (fixed code). Partial indexes on
  `(org_id, subject_type, subject_id)` and `(org_id, contact_id)` for active statuses. Migration
  backfills subject on active runs from `trigger_payload`.
- **Matching rule**: a stop event cancels an active (`pending · running · paused`) run of a workflow
  listing it when **subject events** (`lead.*`, `invoice.*`) carry the same subject as the run, or
  **contact events** (replies, unsubscribe) carry the run's contact. One `UPDATE … RETURNING` per
  event in `_on_event`, before enrolment.
- **No resurrection**: every engine status write after a node runs is compare-and-set on
  `status='running'`; a run cancelled mid-node stays cancelled.
- **Send-time safety check**: before a send, if the workflow stops on lead won/lost (or invoice paid)
  and the run's lead is won/lost/missing (invoice paid/missing) → cancel instead of send. Catches
  missed events and enrolments that raced a close.
- **Pause holds**: engine meeting a paused workflow sets the run `paused` (node + due time kept).
  Resume flips held runs back to `pending` with `next_step_at = max(next_step_at, now)`. Archive
  cancels all `pending · running · paused` runs in one statement.
- UI: "Stop this sequence when…" multi-select in workflow settings; run history shows
  "Stopped: lead lost", "Held: workflow paused", "Deferred to 09:00 (quiet hours)"; pause dialog
  copy "In-progress sequences are held until you resume."

**C — Seeds that work.** Real graphs with seeded, published, vertical-agnostic email templates
(`{{contact.first_name}}`, `{{org.name}}`), status draft, valid → one-click activate:

| Seed | Trigger | Sends (10:00 org time unless noted) | Stop when |
|---|---|---|---|
| New Customer Welcome | `invoice.paid`, re-enrol once | D0 welcome (immediately), D1 getting started, D3 tips, D7 how's it going, D30 review request | unsubscribed |
| New Lead Nurture (replaces Hot Lead Nurture) | `lead.created`, `source ≠ bulk_import` | D1, D3, D7 (D0 is the Lead Confirmation preset) | won, lost, replied |
| Stale Lead Recovery | `lead.stale_30d` | D60, D90 (D30 is the Lead Stale 30d preset) | won, lost, replied, lead worked |
| Invoice Payment Reminders | `invoice.overdue_7d` | D14, D30 (D7 is the Invoice Overdue 7d preset); copy names the invoice number, never an amount | invoice paid |

Gallery + new-org seeding: the four above, Lead Auto-Triage (unchanged), Deal Won Alert
(**draft**, `is_marketing=False`). **Removed** (trigger never fires, or
duplicates something else): Quote Follow-Up, Quote Thank-You, Walk-In Follow-Up, Birthday (preset
covers it), Re-engagement, Repeat Purchase, Feedback + Review (merged into Welcome D7/D30), Team
Onboarding, Daily Digest.

Existing orgs (data migration, logged per org): an old seed is **untouched** when it is draft,
`current_version = 1`, never ran, and still has a send node without `template_id`. Untouched
Welcome / Hot Lead Nurture / Stale Recovery / Invoice Escalation → replaced by the new graph as
version 2 ("Upgraded seed") with templates seeded for that org. Untouched removed seeds → archived.
Daily Digest and Deal Won Alert still at version 1 → **paused** (system defaults cannot be archived).
Anything the owner edited is left alone.

## What this track does NOT do

- No waits on a **date field** ("3 days before renewal date") — HubSpot/ActiveCampaign have it; not
  asked; later track.
- No criteria-based goals (HubSpot goal criteria). The goal node stays a reporting marker.
- No per-contact timezone (org timezone only — contacts have none).
- No digest email (no digest content exists; Daily Digest is paused, not rebuilt).
- No quotes module, no `walk_in.registered` publisher.
- No re-enrolment on lead reopen; no change to re-enrolment rules.
- No lateness cutoff: after a beat outage, due messages go out late rather than never.
- No change to what happens when a graph is edited under parked runs (node missing → errored, as today).

## Decisions

1. **Due time on every pending run + CAS claim; drop the pending reaper.** Reaping by age cannot
   tell "orphaned" from "waiting"; a due time can. The sweep re-dispatching due runs replaces the
   reaper's job. *(Reviewer may prefer keeping a reaper; a beat outage > 1 h would then kill all
   due runs because the reaper runs right after the re-dispatch in the same tick.)*
2. **At-most-once on crash**: `running` > 15 min → `interrupted`, never resent (a duplicate
   marketing email is worse than a missing one; same as follow-up-auto-send Decision 4).
3. **Defer stays on the node**, not a synthetic wait — the gate re-checks opt-out and caps at resume.
4. **Category follows `is_marketing`** — fixes appointment reminders being treated as marketing.
5. **Backfill untouched waits to 3600 s**, including active workflows: that is what the owner saw
   and saved. Changes live behaviour (60 s → 1 h) for affected workflows; the migration logs them.
6. **`days_at_time` counts calendar days in org time** ("Wait 1 day, send at 10:00" after a 15:00
   send = next day 10:00), not "duration then next 10:00" (would give day 2). HubSpot does the
   latter with two separate delays; one step matches how owners describe a schedule.
   Source: [HubSpot — use delays](https://knowledge.hubspot.com/workflows/use-delays) (time-of-day
   delay → next day if past; calendar-date and day-of-week delays);
   [ActiveCampaign — Wait action](https://help.activecampaign.com/hc/en-us/articles/18125306552220)
   (wait period / until day-time / until date field / until conditions).
7. **Stop list = events, not criteria.** HubSpot unenrols on goal criteria and checks them before
   each action and at enrolment
   ([goals](https://knowledge.hubspot.com/workflows/use-goals-in-contact-based-workflows),
   [unenrollment triggers](https://knowledge.hubspot.com/workflows/set-unenrollment-triggers-in-company-deal-ticket-quote-based-workflows)).
   We use an event list + a send-time state check, which covers both moments for the cases owners
   asked for, without a criteria builder.
8. **Per-subject matching** (owner decision): lead events stop only that lead's runs; invoice
   events only that invoice's runs; replies/unsubscribe are per person.
9. **Pause holds and resumes**; HubSpot instead keeps records enrolled but **skips** non-delay
   actions while off, and skipped actions never run
   ([turn off workflows](https://knowledge.hubspot.com/workflows/turn-off-workflows)). Deliberate
   difference: pausing should not silently lose customers' messages.
10. **Allowlisted stop events** — not free text, not `custom.*` (public ingest can publish those).
11. **Seeds avoid double sends with presets** by starting after the preset's touch.
12. **Invoice reminders never quote an amount** — the payload is an enrolment snapshot and partial
    payments would make it wrong.
13. **Archive dead untouched seeds** in existing orgs — they can never run and confuse owners.
14. Zoho CRM / Pipedrive behaviour for the same features — **unsourced**; no `PRODUCT_BRIEF.md`
    covers automation.

## Cases

- Two sweeps / a stale Celery retry dispatch the same run → one CAS claim wins; the other no-ops.
- Celery message lost after a hop → sweep re-dispatches within 60 s.
- Worker dies mid-send → `running` > 15 min → `interrupted`; no resend; visible in run history.
- Beat down 3 h → on restart all due runs are dispatched and sent late; none reaped.
- Pending rows from before the deploy (`next_step_at` NULL) → treated as due, dispatched.
- Send due 23:00 → held to 09:00; quiet window edited meanwhile → re-checked at resume; contact opts
  out overnight → skipped at resume.
- Appointment reminder (preset, not marketing) at 20:30 → sent (transactional bypass).
- New wait node left untouched → 1 h. Old saved graph without a delay → now 1 h (logged).
- "Wait 0 days at 10:00" reached at 11:00 → tomorrow 10:00. Weekdays-only lands Saturday → Monday.
- `until` already passed when the run arrives → continues immediately; > 365 days → rejected at save.
- Org timezone changed while runs are parked → parked times kept; new parks use the new zone.
- Computed 10:00 falls inside quiet hours of a different `quiet_hours_timezone` → deferred by B.
- Two orgs in one sweep → each run uses its own org's timezone (tested).
- Ravi: Flat A lost → only Flat A's runs stop; Villa B's continue. Ravi replies → every Ravi run
  whose workflow stops on reply stops (the reply is from the person).
- Lead closed while its send is in flight → that one message may go; the run then stays cancelled.
- Lead created and lost within seconds, enrolment processed after the loss → send-time check cancels
  at the first send.
- Lead deleted → send-time check finds no lead → cancelled `lead_missing`.
- Lead reopened → no restart (re-enrolment rule decides; "once" never re-enrols).
- Same stop event delivered twice → second update matches no active run.
- Owner edits the stop list → applies at the next event to runs already in flight.
- Workflow paused 10 days → held runs resume from their node; each person gets the pending message
  once, then normal spacing. Stop event while paused → held run cancelled. Archive while paused →
  held runs cancelled.
- A stops the workflow while B edits the stop list → independent rows; last write wins on the list.
- Contact merged → runs already repointed by merge; contact events for the survivor match.
- Org renamed a seeded template / created one with the same name → seeding skips existing names and
  uses its own rows by id.
- Owner edited the old Welcome draft → not upgraded; still a placeholder they can finish.
- Existing org activated nothing → old untouched seeds upgraded/archived/paused per the rule; log lists each.

## Tests (named before code)

- **Step 1 (A):** a run parked 3 days is not touched by the reaper and resumes when due · two
  concurrent `process_step` for one run execute the node once · a dispatch for a run whose
  `next_step_at` is in the future does nothing · a lost dispatch is re-dispatched by the sweep ·
  `running` > 15 min → `errored/interrupted` · NULL-`next_step_at` pending row is dispatched.
- **Step 2 (B):** marketing send at 23:00 IST leaves the run on the send node with `next_step_at =
  09:00` and a `deferred_quiet_hours` step; at 09:00 it sends and advances · transactional workflow
  send at 23:00 sends · explicit node `category` overrides the workflow flag.
- **Step 3 (E+G):** validator rejects `flow_control.wait` without `delay_seconds` and > 30 days ·
  migration sets 3600 on delay-less wait nodes and nothing else · new wait node saves 3600 · schedule
  modal defaults to org tz, hides cron on create, shows it when editing a cron schedule.
- **Step 4 (F backend):** `compute_resume_at` for each mode incl. past-time roll, weekday roll, DST
  gap and overlap, `until` in the past · engine parks with the org's timezone, two orgs differ ·
  validator rejects bad `at_time`, `days` > 30, `until` past or > 365 days.
- **Step 5 (F frontend):** each mode writes the documented config; switching mode clears stale keys.
- **Step 6 (D data):** migration up/down; `tbl_` + RLS pin-tests pass; `start_run` records lead and
  invoice subjects; active-run backfill from `trigger_payload`; API rejects a non-allowlisted stop event.
- **Step 7 (D engine):** `lead.lost` for lead A cancels A's run, not lead B's · reply cancels the
  contact's runs only in workflows listing it · cancel during a running node is not overwritten ·
  send-time check cancels when the lead is won/lost/missing · pause holds, resume releases, archive
  cancels held runs · one SQL statement per stop event.
- **Step 8 (D frontend):** stop picker saves/loads; run history shows stop/held/deferred reasons.
- **Step 9 (C seeds):** new org gets the 4 sequence seeds as valid drafts that activate without edits
  and templates exist · removed seeds absent · Deal Won Alert draft · each seed's waits are
  `days_at_time` 10:00.
- **Step 10 (C existing orgs):** untouched seeds upgraded to v2 with templates · edited seeds untouched ·
  dead untouched seeds archived · v1 Daily Digest / Deal Won Alert paused · re-running is a no-op.

## Steps

| # | Step | Layer |
|---|---|---|
| 1 | A — due time on every pending run, CAS claim, sweep self-heal, `running` reaper | backend |
| 2 | B — defer keeps the run on the node; category follows `is_marketing` | backend |
| 3 | E + G — wait validator + backfill + editor default; schedule modal tz / cron / subtitle | backend + frontend |
| 4 | F — wait modes: `wait_timing` helper, engine park, validator | backend |
| 5 | F — wait editor mode picker | frontend |
| 6 | D — `stop_events`, run subject + `stop_reason`, indexes, backfill, schema allowlist | backend |
| 7 | D — stop on event, CAS writes, send-time check, pause holds / resume / archive | backend |
| 8 | D — "Stop when" picker, run-history reasons, pause copy | frontend |
| 9 | C — seed templates + 4 sequence graphs + gallery cleanup | backend |
| 10 | C — existing orgs: upgrade / archive / pause untouched seeds | backend (migration) |

Order: 1 → 2 before anything that waits or sends late; 4 before 9 (seeds use `days_at_time`);
6–7 before 9 (seeds set `stop_events`). Migration numbers follow whatever is head when each step lands
(currently `0250`).
