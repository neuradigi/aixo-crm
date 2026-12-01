# Workflow sequences — multi-day sends that actually send, stop when they should, at the right time

> **Active again (owner, 2026-12-01).** `tasks/workflow-builder-contract` is paused after its
> step 6a (steps 6b-16 parked). This plan was re-checked against that track's D2, D10, D16, D17.
>
> **Revised 2026-12-01 after the Part C reviewer gate** (Attacker · Architect · Absence). The owner
> accepted the fixes listed in the review summary ("ok, start"); disagreements are recorded under
> Decisions. O1 and O2 were decided by the owner on 2026-12-01 (both the recommended option).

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
- Seeds stay **Draft**.
- The **cron expression** option confuses users — hide it.
- Start with the scheduler fixes (A, B); seeds last.

Owner choices:
- **O1 — decided (owner, 2026-12-01): one sequence per lead**, and the same email never goes to the
  same person twice on the same day.
- **O2 — decided (owner, 2026-12-01): (a).** Builder D17 says installed copies are not rewritten (SQL in
  the report). Recommended here: upgrade only untouched **draft** copies of the four sequences (drafts
  never run, so nothing live changes); SQL to list the dead ones, owner decides.

## What exists today

| Concept | Shape | Cite |
|---|---|---|
| Run engine | `start_run` inserts `pending` run at the trigger node + enqueues `process_step`; `process_step` locks `FOR UPDATE SKIP LOCKED`, flips to `running`, **commits (lock released)**, runs the node, `_advance`s | [`engine.py:205-424`](../../API/src/app/core/workflows/engine.py#L205) |
| Wait parking | `_advance` parks on arrival at a wait node: `next_step_at = now + delay_seconds`, `status=pending`. Missing delay → silent **60 s** default. Normal hops leave `next_step_at` NULL | [`engine.py:585-613`](../../API/src/app/core/workflows/engine.py#L585) |
| Resume sweep | Celery beat every 60 s: `resume_after_wait` dispatches `pending` runs with `next_step_at <= now` (limit 200, oldest first, no per-org share), then schedules, then the orphan reaper | [`tasks.py:85-140`](../../API/src/app/core/workflows/tasks.py#L85), [`celery_config.py:202`](../../API/src/celery/celery_config.py#L202) |
| **Orphan reaper (bug A)** | Errors **every `pending` run whose `started_at` is > 1 h old** — including runs parked on a wait. Any wait > ~1 h kills the run | [`service.py:1989`](../../API/src/app/core/workflows/service.py#L1989), [`data_access.py:1423`](../../API/src/app/core/workflows/data_access.py#L1423) |
| Duplicate dispatch | `process_step` only refuses terminal runs. A stale second dispatch re-runs a `running` node, or runs a parked wait node early (skips the wait) | [`engine.py:284-323`](../../API/src/app/core/workflows/engine.py#L284) |
| Wait-for-event | Handler inserts a `tbl_workflow_event_waits` row and parks `pending` with `next_step_at = expires_at`. Resumed by a matching event (`_resume_matching_waits`) or the 2-min `expire_waits` task — both **delete the wait row, commit, then** call `resume_run`. At expiry the general sweep also sees the run as due and re-runs the handler (re-arms the wait) | [`flow_control.py`](../../API/src/app/core/workflows/actions/flow_control.py), [`trigger_handlers.py:331-376`](../../API/src/app/core/workflows/trigger_handlers.py#L331), [`tasks.py:163-215`](../../API/src/app/core/workflows/tasks.py#L163), [`engine.py:772-887`](../../API/src/app/core/workflows/engine.py#L772) |
| **Quiet-hours defer (bug B)** | Send gate returns `Defer`, handler sets `next_step_at` and returns a skip; engine then `_advance`s past the send → **message dropped** | [`send.py:106-150`](../../API/src/app/core/workflows/actions/send.py#L106) |
| Send category | Node `config.category` defaults to `"marketing"` for every workflow; opt-out and caps are checked **only for marketing** | [`send.py:68-104`](../../API/src/app/core/workflows/actions/send.py#L68), [`compliance.py:318-400`](../../API/src/app/core/workflows/compliance.py#L318) |
| Template category | `marketing / transactional / service`; every preset template is seeded `transactional` | [`templates/seeds.py:246`](../../API/src/app/core/templates/seeds.py#L246) |
| Quiet hours | Org settings, default on 21:00–09:00 Asia/Kolkata (`quiet_hours_timezone`, separate from the org timezone); transactional bypass default on | [`compliance.py:115-254`](../../API/src/app/core/workflows/compliance.py#L115) |
| Template rendering | Variables HTML-escaped by default; Jinja statements rejected | [`templates/variables.py:293-385`](../../API/src/app/core/templates/variables.py#L293) |
| **Wait editor (bug E)** | Writes `delay_seconds` only when amount/unit is edited; a new wait node saves an empty config → engine waits 60 s while the UI said "1 hour" | [`wait-editor.component.ts`](../../APP/src/app/features/user/core/workflows/canvas/editors/wait-editor.component.ts) |
| Wait type names | Three drifted sets: `graph.py` `{flow.wait, flow.wait_for_event}`; `engine._WAIT_TYPES` adds `flow_control.wait`; `engine._WAIT_FOR_EVENT_TYPES` has both spellings. UI waits are never validated | [`graph.py:69`](../../API/src/app/core/workflows/graph.py#L69), [`engine.py:118-127`](../../API/src/app/core/workflows/engine.py#L118) |
| **Schedule modal (G)** | Kinds incl. "Advanced (cron expression)" (server enforces ≥ 5 min); `defaultTimezone` never bound → always **UTC** | [`schedule-config-modal.component.ts:66-71,148`](../../APP/src/app/features/user/core/workflows/canvas/schedule-config-modal.component.ts#L66), [`workflow-canvas.page.html:904`](../../APP/src/app/features/user/core/workflows/canvas/workflow-canvas.page.html#L904) |
| Early stop | Only: workflow **archived** (checked per step), marketing opt-out (per send), `lifecycle.remove_from_workflow` (cancels `pending`/`running`). **Pause does not hold in-flight runs** | [`engine.py:336-344`](../../API/src/app/core/workflows/engine.py#L336), [`models.py:42-56`](../../API/src/app/core/workflows/models.py#L42), [`lifecycle.py:294-345`](../../API/src/app/core/workflows/actions/lifecycle.py#L294) |
| Run ↔ lead | Run stores `contact_id` only; handler context sees the **enrolment-time** lead snapshot | [`engine.py:476-525`](../../API/src/app/core/workflows/engine.py#L476) |
| Re-enrolment | Deduped on `(workflow_id, contact_id)`; **canceled runs don't count** | [`data_access.py:593`](../../API/src/app/core/workflows/data_access.py#L593) |
| Run statuses | `pending · running · completed · paused · canceled · errored` — `paused` unused | [`models.py:68-76`](../../API/src/app/core/workflows/models.py#L68) |
| Event intake | One wildcard bus subscriber `_on_event` sees every event and enrols matching workflows | [`trigger_handlers.py:68-190`](../../API/src/app/core/workflows/trigger_handlers.py#L68) |
| Lead events | `lead.created`, `lead.status_changed`, `lead.converted` (won), `lead.lost`, daily `lead.stale_30d` (once per stale episode) — all with top-level `lead_id` + `contact_id` | [`leads/service.py:395-450,1186-1257`](../../API/src/app/core/leads/service.py#L395), [`automation/scheduler.py`](../../API/src/app/core/automation/scheduler.py) |
| Invoice events | `invoice.sent`, `invoice.paid`, daily `invoice.overdue_7d` (once per invoice) — top-level `invoice_id`, `contact_id`; invoices have no lead; status `draft · issued · paid · void` | [`billing/service.py:398-473`](../../API/src/app/core/billing/service.py#L398), [`billing/models.py:50-54`](../../API/src/app/core/billing/models.py#L50) |
| Reply / bounce / booking events | `whatsapp.message_received`, `email.message_received` (every inbound; auto-reply suppression only on the Mailgun path), `email.replied`, `email.bounced`, `appointment.booked` | [`events/event_catalog.py`](../../API/src/app/core/events/event_catalog.py) |
| Opt-out events | `contact.unsubscribed` / `contact.opt_in_changed` are **never published** | `grep` |
| Never published | `quote.*` (no quotes module), `walk_in.registered`, `lead.stage_changed` | `grep` |
| Gallery seeds | 15 entries; **14 are placeholder graphs** (trigger → sends → goal, no waits, no templates). New orgs get them as drafts (`workflow-safety` D5) | [`templates_gallery.py:94-166`](../../API/src/app/core/workflows/templates_gallery.py#L94), [`seeds.py:63-157`](../../API/src/app/core/workflows/seeds.py#L63) |
| Preset workflows | Active single-step sends incl. Lead Confirmation (`lead.created`), Invoice Paid, Invoice Overdue 7d, Contact Birthday, Lead Stale 30d | [`seeds.py:221-370`](../../API/src/app/core/workflows/seeds.py#L221) |
| Save tiers / version token / loop guard | Draft vs live save tiers; `expected_version` on every edit; `chain_depth` loop guard (builder steps 1-6a) | [`graph_service.py`](../../API/src/app/core/workflows/graph_service.py), [`service.py`](../../API/src/app/core/workflows/service.py), [`engine.py:92-107`](../../API/src/app/core/workflows/engine.py#L92) |
| Workflow-level fields | Live on the workflow row (builder D10), synced/copied by clone/export/import | [`service.py`](../../API/src/app/core/workflows/service.py) |
| Org timezone | `tbl_organizations.timezone`; FE reads it via settings API | [`tenants/models.py:46`](../../API/src/app/core/tenants/models.py#L46), [`settings-api.service.ts:23`](../../APP/src/app/features/user/core/settings/settings-api.service.ts#L23) |
| Contact merge | Already repoints `workflow_runs.contact_id` to the survivor | [`contacts/data_access.py:586-609`](../../API/src/app/core/contacts/data_access.py#L586) |
| Public ingest | Publishes only `custom.<key>`; core prefixes reserved | [`custom_events/service.py:70-80`](../../API/src/app/core/custom_events/service.py#L70) |

## What this track does

**A — Runs survive long waits; one worker per step.**
- Every `pending` run carries `next_step_at` = when it is due (`start_run` and normal hops: *now*;
  waits: the future time). DB rule: `CHECK (status <> 'pending' OR next_step_at IS NOT NULL)`;
  migration backfills old NULL rows to `now()`.
- A node runs only after a compare-and-set claim `pending → running WHERE next_step_at <= now AND
  the run has no event-wait row`, which also stamps `claimed_at`. Duplicate dispatches no-op; a wait
  can never run early.
- Wait-for-event: the general sweep and the claim skip runs that hold an event-wait row.
  `resume_run(run, edge, wait_id)` claims with its own CAS (`pending → running WHERE current_node_id =
  the wait node`) and deletes the wait row **in the same transaction** — no window where the sweep can
  re-arm the wait, and two simultaneous resumes run once.
- The pending reaper is **removed** (the sweep re-dispatches anything due, which also heals lost
  Celery messages). New reaper: a run `running` with `claimed_at` > 15 min ago → its open step is
  marked errored `interrupted`; a step with outside effects (send, record change, webhook, …) is
  **not** re-run — the run moves past it — while flow steps (branch, wait, goal, split, trigger) are
  re-run. At-most-once per message; the rest of the sequence still runs.
- Sweep fairness: at most 25 due runs per org per tick (`row_number() OVER (PARTITION BY org_id)`),
  500 per tick overall; `dispatched_at` lease so a run queued but not yet claimed isn't re-queued for
  5 min.
- Run limits: 500 steps per run and 400 days per run → `errored` with `step_limit` /
  `lifetime_limit`.

**B — Quiet hours hold, never drop.**
- `ActionResult` gains `defer_until`. The engine keeps the run on the same node (`pending`,
  `next_step_at = defer_until`), records the step `deferred_quiet_hours`, does not advance; at resume
  the send re-runs the whole gate (opt-out, caps, quiet hours).
- Guards: `defer_until` must be > now + 60 s, else the send is skipped `defer_invalid`; at most 7
  consecutive deferrals of one node → skipped `deferred_too_long`. Release time gets a per-run offset
  of 0–14 min so a morning's backlog isn't one burst.
- **Category comes from the template** (`marketing` unless the template is `transactional` /
  `service`); a node `category` may only make it stricter (→ `marketing`). The workflow
  `is_marketing` flag no longer decides it — an editor can't flip a promo past opt-out. Presets keep
  working because their templates are already `transactional`.

**E — Wait steps save what they show** (builder D16 bounds). New wait nodes save `{amount: 1, unit:
'hours', delay_seconds: 3600}`. One shared set of wait type names (both spellings) used by the engine
and the validator. Validator: a wait missing its timing fails the live tier only; malformed or out
of range (< 1 min, > 30 days) fails both tiers. **No data migration** — an old wait without
`delay_seconds` shows in the editor as what it does (1 minute).

**G — Schedule modal.** Default timezone = org timezone. "Advanced (cron)" removed from the kind
list for new schedules (still shown when editing an existing cron schedule). Subtitle: "Runs this
workflow on its own at set times — not once per customer. To message each customer on their own
timeline, use a trigger with Wait steps."

**F — Wait modes** (config `mode` from a fixed list; absent = `duration`; unknown → run errored, never
a fallback):

| Mode | Config | Resume time |
|---|---|---|
| `duration` | `amount`, `unit`, `delay_seconds` (60 s – 30 days) | now + delay |
| `days_at_time` | `days` int 0–30, `at_time` `HH:MM`, optional `weekdays` (non-empty, unique, ISO 1–7) | local date(now) + `days` at `at_time` in **org timezone**; ≤ now → next day; rolled to the next allowed weekday (≤ 7 steps); plus a per-run 0–14 min offset |
| `until` | `until_local` `YYYY-MM-DDTHH:MM` | that moment in org timezone; already passed → continue now. Save rejects > 365 days ahead; a past date is allowed (the editor warns) |

One pure DST-safe helper `workflows/local_time.py` (`zoneinfo`; gap → shifted forward, overlap →
first occurrence; invalid zone → UTC + log) used by waits **and** the quiet-hours defer. The engine
reads the org timezone once per park.

**D — "Stop when", goals, and pause holds.**
- `tbl_workflows.stop_rules` JSONB list of rule keys on the row (builder D10), carried by clone /
  export / import;
  validated at save **and** intersected with the allowlist at runtime (exact match, never `custom.*`,
  unique, ≤ 8). Allowlist, each with an outcome:

  | Option | Event / check | Allowed for triggers about | Outcome |
  |---|---|---|---|
  | Lead won | `lead.converted` | lead | goal reached |
  | Lead lost | `lead.lost` | lead | stopped |
  | Lead worked | state check: `lead.last_activity_at > run start` | lead | stopped |
  | Meeting booked | `appointment.booked` | lead, contact | goal reached |
  | Invoice paid | `invoice.paid` | invoice | goal reached |
  | Replied | `whatsapp.message_received`, `email.replied` | any | stopped |
  | Email bounced | `email.bounced` | any | stopped |

  A stop option equal to the trigger event is rejected. (`contact.unsubscribed` dropped — never
  published; the per-send opt-out gate already blocks opted-out people.)
- Run columns: `entity_type` + `entity_id` (`lead` / `invoice`), set at `start_run` **only** for core
  `lead.*` / `invoice.*` triggers and only if the id exists in the run's org (`custom.*` → none);
  `end_reason` (fixed code for every non-natural end: stop option, `lead_missing`, `invoice_void`,
  `archived`, `removed_by_workflow`, `interrupted`, limits). Guarded backfill of active runs from
  `trigger_payload` (UUID regex + trigger type, never a bare cast). Partial indexes
  `(org_id, entity_type, entity_id)` and `(org_id, contact_id)` on active statuses.
- **Enrolment key** (O1): a **lead**-triggered workflow's "once" / "daily" counts per lead; every
  other workflow per person — an invoice-triggered Welcome must not restart on each paid invoice
  (per-invoice reminders use "never"; the event's own id already blocks duplicates). Runs ended by a
  stop rule still count as enrolled.
- **Stopping**: in `_on_event`, before enrolment, one `cancel_active_runs` statement (filtered by the
  server-resolved `org_id`) ends matching `pending · running · paused` runs with the option's outcome.
  The same DAL function serves archive and `remove_from_workflow` (which learns `paused`).
- **No resurrection**: every engine status write after a node runs is compare-and-set
  (`transition_run`); a run ended mid-node stays ended.
- **Live record per step**: the handler context loads the run's live lead / invoice by
  `(entity, org)`; before a send the stop options are checked against it (lead won/lost/missing,
  lead worked, invoice not `issued`). Runs without an entity skip the check.
- **Same email, same day** (O1): a send is skipped `duplicate_today` when the person already got that
  template today (org time).
- **Pause holds**: a run reaching a paused workflow becomes `paused` (node + due time kept); resume
  flips them back to `pending` (`next_step_at = max(next_step_at, now)`); the sweep also releases
  `paused` runs of active workflows (closes the pause/resume race). Archive ends all active and held
  runs. Analytics / counters treat `paused` as active.
- **Editing under parked runs**: saving an active workflow that removes a step people are waiting on
  returns a warning with the count (runs still error at that step, as today).
- UI: "Stop this sequence when…" picker (filtered by trigger type) in the trigger editor's workflow
  settings; run history shows "Goal: lead won", "Stopped: replied", "Held: workflow paused",
  "Deferred to 09:07 (quiet hours)"; pause dialog copy "In-progress sequences are held until you
  resume."

**C — Seeds that work.** Real graphs, seeded published email templates referenced by a stable
`seed_key` (new nullable column on templates, unique per org — never matched by name), status draft,
pass the live tier → one-click activate. Gallery send nodes carry the template `seed_key`, resolved
per org at seed **and** clone time. Template seeds are one data-driven list in
`core/templates/seeds.py`. Activation warns when the org has no email sender.

| Seed | Trigger | Sends (10:00 org time unless noted) | Stop when |
|---|---|---|---|
| New Customer Welcome | `invoice.paid`, once | D0 welcome (1 h after payment, after the receipt preset), D1 getting started, D3 tips, D7 how's it going, D30 review request | — (opt-out gate) |
| New Lead Nurture (replaces Hot Lead Nurture) | `lead.created`, `source ≠ bulk_import` | D1, D3, D7 (D0 is the Lead Confirmation preset) | won (goal), lost, replied, meeting booked (goal) |
| Stale Lead Recovery | `lead.stale_30d` | D60, D90 (D30 is the Lead Stale 30d preset) | won, lost, replied, lead worked |
| Invoice Payment Reminders | `invoice.overdue_7d`, re-enrol never | D14, D30 (D7 is the Invoice Overdue 7d preset); transactional templates; copy names the invoice number, never an amount | invoice paid (goal) |

Gallery + new-org seeding keeps Lead Auto-Triage and Deal Won Alert (builder D17: Notify user,
draft). **Removed** (trigger never fires, or duplicates another): Quote Follow-Up, Quote Thank-You,
Walk-In Follow-Up, Birthday (preset), Re-engagement, Repeat Purchase, Feedback + Review (merged into
Welcome D7/D30), Team Onboarding, Daily Digest. Existing orgs: per **O2**.

## What this track does NOT do

- No waits on a **date field** ("3 days before renewal date") — HubSpot/ActiveCampaign have it; later.
- No criteria builder for goals/stops (fixed options above).
- No per-contact timezone; quiet hours keep their own timezone setting (merging the two settings is a
  product change, not made here).
- No version pinning of runs (runs follow the live graph).
- Follow-ups (moved out for speed, owner 2026-12-01): warn when saving an active workflow that
  removes a step people are waiting on (Step 10); warn on activation when the org has no email
  sender (Step 11).
- No digest email, no quotes module, no `walk_in.registered` publisher.
- No hardening of the inbound pipeline (spoofed replies, unsubscribe-link tokens) — separate track.
- No lateness cutoff: after a beat outage, due messages go out late rather than never.
- No change to the schedules' own next-fire calculator (workflow-scheduling owns it).
- Runs already killed by bug A are not revived; the Step 1 report gives SQL to list them.

## Decisions

1. **Due time on every pending run + CAS claim; no pending reaper.** Age can't tell orphaned from
   waiting; a due time can, and the sweep re-dispatching due runs replaces the reaper.
2. **At-most-once per message, not per run** (reviewers): an interrupted step with outside effects is
   skipped, flow steps re-run, the sequence continues.
3. **Defer stays on the node** — the gate re-checks opt-out and caps at resume.
4. **Category from the template**, node override stricter-only (Attacker #1). Rejected: following the
   workflow `is_marketing` flag (any editor can flip it).
5. **Wait backfill: none** — builder D16 (owner: nothing changes behaviour on its own).
6. **`days_at_time` counts calendar days in org time** ("Wait 1 day, send at 10:00" after a 15:00
   send = next day 10:00). HubSpot uses separate delay types (time of day → next day if past;
   calendar date; day of week) — [use delays](https://knowledge.hubspot.com/workflows/use-delays);
   ActiveCampaign: wait period / until day-time / until date field / until conditions —
   [Wait action](https://help.activecampaign.com/hc/en-us/articles/18125306552220). HubSpot spreads
   time-window sends over 15 minutes —
   [workflow settings](https://knowledge.hubspot.com/workflows/manage-your-workflow-settings); we
   spread over 0–14 min.
7. **Stop options = events + state checks, each with an outcome.** HubSpot unenrols on goal criteria
   before each action and at enrolment and counts it as a conversion
   ([goals](https://knowledge.hubspot.com/workflows/use-goals-in-contact-based-workflows),
   [unenrollment](https://knowledge.hubspot.com/workflows/set-unenrollment-triggers-in-company-deal-ticket-quote-based-workflows));
   sequences also stop on meeting booked and bounce
   ([sequences](https://knowledge.hubspot.com/sequences/unenroll-from-sequence)). Won / paid / booked
   are **goal reached**, so conversion analytics and A/B winners stay right (Architect #5). The goal
   node stays a reporting marker.
8. **Per-entity runs** (owner): lead events stop only that lead's runs; invoice events only that
   invoice's. Pipedrive enrols deals/leads, HubSpot enrols per object —
   [Pipedrive sequences](https://support.pipedrive.com/en/article/sequences).
9. **Pause holds and resumes**; HubSpot keeps records enrolled but skips non-delay actions while off
   ([turn off](https://knowledge.hubspot.com/workflows/turn-off-workflows)). Deliberate: pausing
   should not silently lose customers' messages.
10. **Seeds avoid double sends with presets** by starting after the preset's touch; Welcome D0 waits
    1 h so it doesn't land with the receipt.
11. **Invoice reminders never quote an amount** (enrolment snapshot; partial payments).
12. **Templates by `seed_key`, never by name** (Attacker #9 / Architect #10).
13. Zoho CRM behaviour — **unsourced** except cadence unenrolment criteria
    ([Zoho cadences](https://help.zoho.com/portal/en/community/topic/new-in-cadences-option-to-resume-or-restart-follow-ups-when-re-enrolling-records-into-a-cadence-and-specify-custom-un-enrollment-criteria?page=47)).
14. **Disagreed with reviewers:** cron is already limited server-side (≥ 5 min) — hiding it is UX
    only · showing "lead won/lost" in run history leaks nothing new (the trigger payload already
    shows lead status to the same viewers) · spoofed replies / unsubscribe tokens belong to the
    inbound pipeline (follow-up-auto-send relies on the same events) · "activated untouched
    placeholders" can't exist (activation needs templates) · version pinning is out of scope (warn
    only) · quiet-hours timezone stays its own setting.

## Cases

- Two sweeps / a stale retry dispatch the same run → one CAS claim wins; the other no-ops.
- Celery message lost after a hop → sweep re-dispatches after the 5-min lease.
- Worker dies mid-send → after 15 min the step is `interrupted`, the send is not repeated, the run
  continues with the next step. Dies mid-branch → the branch re-runs.
- Beat down 3 h → on restart all due runs are dispatched (25 per org per tick) and sent late; none reaped.
- Org A has 10k runs due at 10:00, org B one → B's run goes in the first tick.
- Event and timeout resume the same wait at once → one claim wins; the wait row goes in that
  transaction; the other no-ops. Expiry no longer re-arms the wait.
- Send due 23:00 → held to 09:00 + offset; window edited meanwhile → re-checked; person opts out
  overnight → skipped at resume. Window misconfigured (start = end) → `defer_invalid`, not a loop.
- Appointment reminder at 20:30 → template is transactional → sent.
- Editor flips `is_marketing` off on a promo → category still from the (marketing) template → opt-out
  and quiet hours apply.
- New wait node left untouched → 1 h. Old saved wait without a delay → shown as 1 minute.
- "Wait 0 days at 10:00" reached at 11:00 → tomorrow 10:00. Weekdays-only lands Saturday → Monday.
- `until` passed when the run arrives → continues now. Saving an old workflow with a past `until` works.
- Org timezone changed while runs are parked → parked times kept; new parks use the new zone. Org
  timezone invalid → UTC, logged.
- Ravi: Flat A lost → only Flat A's runs end. Ravi replies → every Ravi run whose workflow stops on
  reply ends. Two leads same day → second identical email skipped `duplicate_today` (O1).
- Lead closed while its send is in flight → that one message may go; the run then stays ended.
- Lead created and lost within seconds, enrolment processed after → pre-send check ends it.
- Lead or invoice deleted → `lead_missing` / `invoice_missing` at the next send. Invoice voided → ended.
- Lead reopened → no restart. Customer unsubscribed and paid again → Welcome does not restart (ended
  runs count as enrolled).
- Owner adds "Lead lost" to a contact-triggered workflow → rejected (not allowed for that trigger).
- Stop event delivered twice → the second matches no active run.
- Workflow stops on reply and itself sends a WhatsApp that the person answers → the reply ends it
  (intended).
- Paused 10 days → held runs resume from their node; each person gets the pending message once.
  Pause and resume at the same moment → any run left `paused` is released by the next sweep.
  Stop event or archive while paused → held runs end.
- A edits the stop list while B pauses → separate fields, both under `expected_version`.
- Contact merged → runs repointed by merge; duplicate runs of one workflow for the survivor →
  `duplicate_today` stops double emails.
- Employee creates a template named like a seed → ignored (seed_key); seed inserts its own row.
- Seeded template later archived by the owner → that step skips (existing rule); activation of a
  workflow pointing at it fails the live tier.
- Custom event payload carries a foreign or garbage `lead_id` → no entity recorded; migration backfill
  skips it.

## Tests (named before code)

- **Step 1:** a run parked 3 days is untouched and resumes when due · two concurrent claims execute a
  node once · a dispatch before `next_step_at` does nothing · a run holding an event-wait row is not
  swept or claimed; `resume_run` claims it and deletes the wait row once, a second resume no-ops ·
  `running` with `claimed_at` 20 min ago on a send → step `interrupted`, run moved to the next node;
  on a branch → re-run · migration up/down, NULL due times backfilled, the CHECK rejects a pending run
  without a due time.
- **Step 2:** org A with 100 due runs and org B with 1 → B dispatched in the first tick · a run
  dispatched < 5 min ago is not re-queued · step / lifetime limits error the run.
- **Step 3:** marketing send at 23:00 IST stays on the node until 09:00–09:14 and then sends ·
  transactional template sends at 23:00 · `is_marketing=false` with a marketing template is still
  opt-out gated · node override can tighten, never loosen · start = end window → `defer_invalid` ·
  8th deferral → `deferred_too_long`.
- **Step 4:** live tier rejects a wait without timing; both tiers reject < 1 min / > 30 days, both
  spellings · new wait node saves 3600 · schedule modal: org tz default, cron hidden on create, shown
  when editing a cron schedule.
- **Step 5:** `local_time` for each mode incl. past-time roll, weekday roll, DST gap / overlap,
  invalid zone, offset range · quiet-hours defer uses it · engine parks with each org's timezone ·
  validator rejects bad `at_time`, `days`, `weekdays`, unknown mode, `until` > 365 days.
- **Step 6:** each mode writes the documented config; switching mode clears stale keys; past `until` warns.
- **Step 7:** migration up/down, `tbl_` + RLS pin-tests · entity recorded for lead/invoice triggers,
  none for `custom.*` or a foreign id · guarded backfill survives garbage payloads · stop options
  rejected outside the allowlist or the trigger type · "once" per entity; ended runs count.
- **Step 8:** `lead.lost` for lead A ends A's run, not B's, outcome stopped; `lead.converted` → goal
  reached · reply ends the contact's runs only in workflows listing it · org isolation with the same
  id in two orgs · an end during a running node is not overwritten · archive / `remove_from_workflow`
  end held runs · one SQL statement per stop event.
- **Step 9:** live lead in the handler context · pre-send check ends on won/lost/missing/worked and on
  void/missing invoice · `duplicate_today` · pause holds, resume releases, sweep releases a run left
  `paused` on an active workflow.
- **Step 10:** picker shows only options valid for the trigger; save/load; run history reasons;
  removed-step warning with count.
- **Step 11:** new org gets the 4 seeds as live-valid drafts with their templates by `seed_key`;
  gallery clone resolves keys; removed seeds absent; no-sender activation warning.
- **Step 12:** per O2.

## Steps

| # | Step | Layer |
|---|---|---|
| 1 | A — due time on every pending run, CAS claim, wait-for-event claim, interrupted reaper | backend |
| 2 | A — sweep fairness (per-org share, dispatch lease), run limits | backend |
| 3 | B — quiet hours hold on the node; category from the template | backend |
| 4 | E + G — wait validator + shared type names + editor default; schedule modal | backend + frontend |
| 5 + 6 | F — wait modes: `local_time` + `wait_timing` (shared with quiet hours / the validator), engine park, editor mode picker — done together (owner, 2026-12-01) | backend + frontend |
| 7 | D — data: `stop_rules`, run entity + `end_reason`, indexes, guarded backfill, allowlist, enrolment key (O1) | backend |
| 8 + 9 | D — stop on event with outcomes, row-lock against resurrection, archive / remove-from-workflow, live record in context, pre-step checks, `duplicate_today` (O1), pause holds / resume / sweep release — done together (owner, 2026-12-01) | backend |
| 10 | D — "Stop when" picker, run-history reasons, pause copy, removed-step warning | frontend + small backend |
| 11 + 12 | C — template `seed_key`, 4 ready-made sequences + 12 templates, gallery cleanup + clone, existing orgs' untouched seeds upgraded (O2 = a) — done together (owner, 2026-12-01) | backend |

Order: 1 → 2 → 3 before anything that waits or sends late; 5 before 11 (seeds use `days_at_time`);
7–9 before 11 (seeds set `stop_rules`). Migration numbers follow whatever is head when each step
lands (currently `0251`).
