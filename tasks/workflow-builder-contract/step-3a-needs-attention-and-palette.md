# Step 3a — "Needs attention" + palette driven by the engine

## Goal

The workflows list flags live / paused workflows that couldn't go live, the palette offers only
steps the engine can run (and the user may use), and a saved step the engine can't run shows
why instead of an editor.

## Scope

1. Backend: `service.live_issue(workflow)` (live tier of `validate_graph`, in memory);
   `WorkflowRead.live_issue` filled on `GET /workflows` and `GET /workflows/{id}`.
2. `canvas/action-types.store.ts` (new): loads `GET /workflows/action-types` once;
   `canAdd`, `cantRunReason`, `notPermitted`; falls back to the static registry if the list
   can't load (the server still refuses anything that can't go live).
3. `node-palette`: lists only `canAdd` types (nothing until the list arrives).
4. `node-editor`: "This step can't run" panel (reason + "use Delete") instead of the editor;
   amber note when the step needs a permission the user lacks.
5. `workflows.page.html`: "Needs attention" badge (tooltip = reason) on non-draft,
   non-archived rows, table + mobile cards.

Until 3b renames canvas types to the engine's names, steps with old canvas names (tag, enroll,
update field) are not offered — they never ran.

## Tests

`test_action_contract.py::test_live_issue_names_what_blocks_going_live` · `ng build`, eslint,
prettier · manual: palette hides unavailable steps; an old `tag.add` node opens the "can't run"
panel; an active workflow with such a node shows "Needs attention" in the list.
