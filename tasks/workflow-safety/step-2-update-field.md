# Step 2 — Update field: merge custom fields, writable paths only, real stage moves

## Goal

A workflow "Update field" step never erases a record's other custom fields, can only write
fields that are meant to be written, and "Update stage" really moves the lead.

## Scope

1. `contacts/service.update_contact(merge_custom_data=True)` (needs `org_id`) and
   `leads/service.update_lead(merge_into_org=…)`: row-locked load + merge.
2. `leads/data_access.lock_lead`.
3. `workflows/actions/records.py`: `_field_patch` writable-path rule; merge flag; stage via
   `move_stage_for_lead` (actor may be `None`).

## Tests

`tests/workflows/test_record_actions.py`: contact + lead custom-field merge keeps the other keys ·
undefined custom key refused · `org_id`, `assigned_to_id`, `custom_data`, `custom_data.`,
`custom_data.a.b`, unknown path → `field_not_editable` · stage move to Won updates status ·
Lost without a reason refused.
