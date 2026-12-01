# Step 7 — Stop-rule data: which lead / invoice a run is about, the rules, why a run ended

## Goal

Lay the data for "stop this sequence when…": each workflow stores its stop rules, each run knows the
lead or invoice it is about, and a lead's second sequence isn't blocked by the person's first
(owner decision O1). Nothing stops runs yet — that is Step 8.

## Scope

1. `workflows/stop_rules.py` (new, pure): the fixed rules — lead won (goal), lead lost, lead worked
   on (state check only), meeting booked (goal), invoice paid (goal), replied, email bounced — each
   with its events, the record kind its trigger must be about, and its outcome. `validate` (unknown
   key, > 8, rule not fitting the trigger, rule equal to the trigger event → refused),
   `entity_ref` (lead / invoice id from a core `lead.*` / `invoice.*` event only),
   `STOP_REASON_PREFIX` (`stop:`).
2. Migration `0254_workflow_stop_rules` (up / down / up verified): `tbl_workflows.stop_rules` JSONB
   (default `[]`, CHECK array); `tbl_workflow_runs.entity_type`, `entity_id`, `end_reason`; partial
   indexes on active runs by `(org_id, entity_type, entity_id)` and `(org_id, contact_id)`; guarded
   backfill of active runs (workflow trigger is a core lead / invoice event, id matches the UUID
   pattern, record exists in the run's org — never a bare cast).
3. `models.py`, `schemas.py`: `stop_rules` on create / update / read / export (keys are a Literal →
   anything else is a 422).
4. `service.py`: rules checked against the trigger on create, and on update whenever the rules or
   the graph change (`InvalidGraph` 422 "Stop rules: …"); export includes them. `router.py`: import
   and clone carry them.
5. `trigger_handlers.py`: a run started by a core lead / invoice event records that record — only
   if it exists in the workflow's org; a **lead**-triggered workflow's "once" / "daily" counts per
   lead, every other workflow per person (an invoice-triggered Welcome must not restart on each
   paid invoice). `engine.start_run(entity=…)`.
6. `data_access.find_existing_run`: optional entity key; runs ended by a stop rule
   (`end_reason` `stop:…`) still count as enrolled.

## Tests

Skipped at the owner's request (2026-12-01, "no test, fast"). Named for later: entity recorded for
lead / invoice triggers, none for `custom.*` or another org's id · backfill survives garbage
payloads · stop rules refused outside the list, for the wrong trigger, or equal to the trigger ·
"once" per lead for lead triggers, per person otherwise · stop-ended runs count as enrolled.
