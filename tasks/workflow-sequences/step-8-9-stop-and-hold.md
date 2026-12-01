# Steps 8 + 9 — Sequences stop when they should; pause holds them

Done as one step at the owner's request (2026-12-01).

## Goal

A lead won / lost, a reply, a paid invoice ends the matching sequences at once — only that lead's /
invoice's runs (O1) — and a close the event missed is still caught before the next step. A run
ended while its step executes stays ended. Pausing a workflow holds its runs instead of letting them
carry on; resuming continues them; archiving ends them. The same email never goes twice in a day.

## Scope

1. `data_access.py`: `ACTIVE_RUN_STATUSES` (pending · running · paused); `lock_run_status`
   (row lock); `end_runs_for_stop_rule` (one `UPDATE … RETURNING`, org-scoped, joins workflows whose
   `stop_rules` contain the rule; entity rules match `(entity_type, entity_id)`, contact rules
   match `contact_id`); `end_active_runs` (archive / remove-from-workflow, includes held runs);
   `release_held_runs` (paused → pending for active workflows, due ≥ now); `sent_template_since`;
   in-progress counters count pending + running + paused.
2. Migration `0255_workflow_run_contact_index` (up / down / up verified): full `(org_id,
   contact_id)` index replaces the active-only one (the same-day check reads finished runs too).
3. `trigger_handlers._on_event`: before anything else, `_end_runs_for_stop_event` — for each rule
   listing the event: goal rules (lead won, invoice paid, meeting booked) → `completed /
   goal_reached`, others → `canceled`; `end_reason = stop:<rule>`; commits.
4. `engine.py`:
   - Paused workflow → run held (`paused`, node and due time kept). Archived → ended `archived`.
   - Before every step: the run's live lead / invoice (org-checked) against the workflow's rules —
     won / lost / worked on (last activity after the run started) / missing; invoice paid / void /
     missing → run ended with the matching `end_reason`.
   - Handler context overlays the live record's status (and a lead's stage and owner).
   - After a step's handler (and in the error path and `resume_run`), the run row is locked; if it
     was ended meanwhile, only the step's own result is written.
   - The 60 s sweep first releases runs held on workflows that are active again (pause/resume race).
5. `service._transition_status_in_session`: archive → `end_active_runs`; paused → active →
   `release_held_runs`.
6. `actions/lifecycle.py`: "Remove from workflow" uses `end_active_runs` (one statement; held runs
   too; `end_reason = removed_by_workflow`).
7. `actions/send.py`: `duplicate_today` — email / WhatsApp / adapter sends skip when the person got
   the same template from any workflow today (org time).

## Tests

No new tests (owner: fast). Regression run: engine / due-time, lifecycle, wait-for-event,
validator, wait timing, persistence, compliance — 127 pass; the one failure
(`test_mark_converted_flips_lead_to_won`, leads audit-log FK) predates this track. Named for
later: lead A lost ends A's run not B's; won → goal reached; reply ends only listing workflows;
same id in two orgs isolated; ending during a step isn't overwritten; archive / remove end held
runs; pre-step checks (won / lost / worked / missing / void); duplicate_today; pause holds, resume
releases, sweep releases a stranded hold.
