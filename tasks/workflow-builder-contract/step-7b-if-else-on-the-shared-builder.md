# Step 7b — If/else on the shared builder, checked against the current record

## Goal

An If/else step saves what the engine runs, goes live, and decides on the lead's and contact's
current values. Before: the canvas saved one `conditions` tree (its own shape) with `yes` / `no`
exits; the engine reads `branches` and needs an `else` exit, so it could never be saved and would
always have taken `else`.

## Scope

1. Engine contract: `branch.if` has a config model (`BranchIfConfig`: `branches` = arms of
   `label` + `conditions`, 1-20). Draft may wait for its condition; live needs it; unknown keys
   (the old canvas `conditions`) fail both tiers.
2. What conditions read (`flow_control._condition_root`): the event payload — the same paths as
   trigger filters / `GET /workflows/condition-fields` — with the run's current contact and lead
   over their snapshot; `trigger_payload` / `run_state` stay reachable for older paths.
3. Current record (`engine._build_handler_context`): the live lead overlay now also carries
   `source`, `score`, `budget`, `custom_data` (it had status / stage / owner); the live contact
   carries `custom_data`.
4. Canvas: the If/else editor uses `crm-condition-builder` with the trigger event's fields and
   saves `{branches: [{label: "yes", conditions}]}`; exits are `yes` / `else` (registry, edge
   colour). `editors/condition-fields.ts` is the one field/value loader for the trigger and
   If/else editors. The canvas's own builder (`conditions-builder.component.*`) and its condition
   types in `editor-contract.ts` are deleted.
5. **Bug fixed (leads):** lead events sent `source` as `str(LeadSource.x)` = `"LeadSource.manual"`
   on Python 3.11+, so every condition on the source failed — e.g. the Lead Confirmation preset's
   "not a bulk import" filter was always true. They now send the plain value.

No migration: no saved graph can hold the old If/else shape (it never passed the save check),
and no built-in workflow uses If/else.

## Tests

`test_if_else.py` (editor shape goes live; draft without a condition saves, live doesn't; old
canvas shape refused; trigger paths + current lead / contact values decide; run context carries
the lead's current source / score / budget / custom fields; lead events can't send the enum's
`str()`) · `test_branch_handler.py`, `test_condition_fields.py`, `test_graph_validator.py` ·
`test_system_default.py` (Auto-Triage has one Goal step — from 6b) · `ng build`, eslint,
prettier · manual: If/else after a "Lead created" trigger → "Status is Won" → the yes / else
exits draw; turning the workflow on works.
