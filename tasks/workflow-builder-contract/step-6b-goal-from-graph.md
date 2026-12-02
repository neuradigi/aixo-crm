# Step 6b — The goal comes from the graph; saves can't set the status

## Goal

A Goal step someone adds on the canvas is counted (runs that end on it are "goal reached"), and
nobody can set a workflow's goal or status through a plain save.

## Scope

1. `graph.goal_node_id(graph)`: the id of the one `flow_control.goal` step, or `None`; two or
   more → `InvalidGraph("A workflow can have only one Goal step.")`. `validate_graph` checks it
   (both tiers) and drops its `goal_node_id` argument (so does `validate_graph_with_db`).
2. The service sets `tbl_workflows.goal_node_id` from the graph on create, on every graph save
   and on rollback. Import, clone and gallery clone go through create, so they derive it too.
   System seeding already writes the same value (the id of the seed's Goal step).
3. Write schemas (D11): `WorkflowCreate` / `WorkflowUpdate` no longer accept `goal_node_id`;
   `WorkflowUpdate` no longer accepts `status` (activate / pause / archive endpoints only).
   `WorkflowExport` still accepts `goal_node_id` from older export files and ignores it; export
   no longer writes it.
4. Migration `0258_workflow_goal_from_graph`: existing rows get the derived value (rows with
   more than one Goal step keep theirs). Dev DB: 84 workflows, 0 changed, 3 with two Goal steps
   (the built-in Lead Auto-Triage installed earlier — see 5).
5. The built-in **Lead Auto-Triage** had a second Goal step after its Slack alert (the Slack step
   had two exits; the engine follows one). The Slack step now joins the main path, which ends at
   the one "Lead triaged" Goal step. Installed copies are not rewritten (D17); their next save asks
   to remove the extra Goal step.
6. Gallery clone no longer stamps the dead `__valid` flag into send steps; its name-collision
   retry keeps the stop rules (it used to drop them).
7. Frontend API types drop `goal_node_id` / `status` from the save payloads.

## Tests

`test_goal_and_reenrollment.py` (goal / status not accepted; create, save and rollback derive the
goal; two Goal steps refused) · `test_graph_validator.py` (two Goal steps) · existing tests
updated: `test_version_history.py`, `test_action_availability.py`, `test_gallery_clone.py`.
Not caused here: `test_preset_workflow_seeds.py` (preset names / `neq` op) and
`test_sequences_absorption.py` (`alembic.versions` import) fail the same way without this step.
