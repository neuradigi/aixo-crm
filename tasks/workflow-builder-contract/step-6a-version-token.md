# Step 6a — Saves can't overwrite each other

## Goal

Two people editing the same workflow can't silently overwrite each other: every save, activation
and rollback says which version it's based on, and a stale one is refused with "someone else
saved first" while the editor keeps the unsaved changes on screen.

Step 6 of the plan was split (size rule): **6a** here; **6b** write schemas stop taking
`status` / `goal_node_id` and the server derives the goal (+ backfill); **6c**
`re_enrollment_rule` lives on the workflow row and Wait always writes its real duration.

## Scope

1. `WorkflowUpdate.expected_version` — required for every change but a folder move (a move
   can't overwrite anyone's steps); `WorkflowActivateRequest.expected_version` (activate now
   takes a body); `RollbackRequest.expected_version`.
2. `service._get_workflow_at_version`: with a version, the row is locked until commit
   (`data_access.lock_workflow`, `FOR UPDATE`) and a mismatch raises
   `WorkflowVersionConflict(current_version)`; used by `update_workflow`, `change_status`,
   `rollback_workflow`. `None` is the system (A/B pairing, tests).
3. Router: 409 `{"code": "version_conflict", "current_version", "message"}`.
4. Canvas page: save sends the loaded `current_version`; activate / rollback send it; pause,
   activate and rollback keep `loadedWorkflow` current. On a conflict the banner + toast say the
   changes are still on screen and to use Discard to load the latest; auto-save stops until
   reload (a conflict toasts even from auto-save). "Save & activate" used to pop the change-note
   modal and activate the **old** version at once; it now saves (note "Saved before turning
   on") and activates exactly the version that save produced.
5. Workflows list: the row toggle and bulk activate send each row's version.

## Tests

`test_version_token.py` (version required except folder move; stale update / activate /
rollback refused with the saved version; latest version saves; 409 shape) · existing update /
activate callers in `test_service.py`, `test_version_history.py`, `test_router.py` send the
version · `test_ab_testing.py` registers the goal step (other modules clear the registry) ·
`ng build`, eslint, prettier · manual: open a workflow in two tabs, save in one, then save in
the other → "Someone else saved…", the canvas keeps the edits; Discard loads the saved version.
