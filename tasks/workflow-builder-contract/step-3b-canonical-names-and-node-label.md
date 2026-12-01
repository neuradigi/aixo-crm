# Step 3b — Canonical step names + node-level label

## Goal

The canvas uses the engine's step names, so the steps that never ran (Add / Remove tag, Enroll in
/ Remove from workflow, Update contact / lead field) work and come back to the palette. A step's
display name and the editor's "missing settings" flag leave `config`, which now holds only the
step's settings.

## Scope

1. `node-type-registry.ts`: renamed to the engine's names — `record.update_contact_field`,
   `record.update_lead_field`, `tagging.add_tag`, `tagging.remove_tag`, `tagging.add_to_list`,
   `tagging.remove_from_list`, `tagging.set_lead_score`, `lifecycle.enroll_in_workflow`,
   `lifecycle.remove_from_workflow`, `lifecycle.enroll_in_sequence`,
   `lifecycle.remove_from_sequence`. Removed (the engine has no such step):
   `record.update_appointment`, `record.create_quote`, `lifecycle.block`, `lifecycle.archive`;
   the quote editor is deleted. Saved nodes with old names open the "This step can't run" panel
   (D14 — flagged, not converted).
2. Editor dispatch + `tagging` / `lifecycle` / `enroll` / `update-field` editors match on the new
   names. The enroll editor handles the two workflow steps only (sequence steps are unavailable)
   and writes `workflow_id`; the update-field editor writes `field_path` — the keys the engine
   reads, so the returning steps don't save settings the run ignores. Pickers come in steps 10
   and 12.
3. `canvas-state.service.ts`: the display name is `node.label` (`GraphNode.label`, step 1);
   `setNodeLabel`. Loading a graph moves an old `config.label` onto the node and drops
   `config.__valid`. Editor validity is screen-only (`invalidNodeIds` / `setNodeValidity`):
   never saved, not in undo, and it no longer marks the workflow dirty. Copy / paste and
   duplicate carry the label.
4. Node card, toolbar issue-chip and node editor read `node.label` / `invalidNodeIds`; the label
   input is capped at 200 characters (server limit).
5. Backend readers prefer the node label, then the old `config` spot: run detail
   (`service.py`) and analytics (`analytics._node_label`).

## Tests

`test_node_label.py` · `test_action_contract.py`, `test_action_availability.py` · `ng build`,
eslint, prettier · manual: the palette offers Add tag, Enroll in workflow, Update contact field;
an old `tag.add` node opens the "can't run" panel; renaming a step and saving stores `label` on
the node (not in `config`); opening a step's editor no longer marks the workflow unsaved.
