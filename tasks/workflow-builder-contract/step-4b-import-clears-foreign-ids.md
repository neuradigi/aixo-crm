# Step 4b — Import clears ids from other companies

## Goal

Importing a workflow exported from another company (or an old export whose targets were
deleted) lands as a draft without those ids, and the user is told which steps need picking
again.

## Scope

1. `actions.iter_org_refs(model, config)` now walks the **saved config** (raw JSON) by the
   model's id-typed fields, so half-built drafts work too; yields `OrgIdRef(path, kind, value)`
   with `field` text (`rows[0].owner`). Values that aren't ids are left to the config check.
2. `graph_service.py`: `_foreign_refs` (one query per kind) is shared by the live-tier check and
   the new `clear_foreign_ids(session, *, org_id, graph) -> (graph, cleared)`: list entries are
   removed, single settings emptied; a send step's unreadable `template_id` counts as foreign.
   The input graph is not changed.
3. `service.import_workflow` uses it (replaces a query per template and the `__valid` stamp)
   and returns `(workflow, cleared)`; the import still lands as a draft through
   `create_workflow`.
4. `POST /workflows/import` returns `WorkflowImportResult` = `WorkflowRead` + `cleared:
   [{node_id, step, setting}]`.
5. Canvas page: after import, a warning toast lists what was cleared ("Not in this
   organization: Assign (user), Welcome (template_id) +2 more").

## Tests

`test_org_refs.py` (finding ids in saved config, incl. a variable that isn't an id; import
clears foreign list entry / single / nested-row ids and lists them, keeps own ids, leaves the
input as is; own ids clear nothing) · `test_version_history.py` (unknown template cleared and
listed; round trip; name suffix) · `ng build`, eslint, prettier · manual: export a workflow,
change a send step's `template_id` in the JSON to a random UUID, import → the draft opens, the
toast names the step, the step has no template.
