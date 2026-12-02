# Step 10 — Tag, contact-group and workflow pickers; group steps work

## Goal

Add / Remove tag, Add to / Remove from group and Enroll in / Remove from workflow are set up from
pickers and save what the engine runs; the group steps (registered unavailable since step 2)
now actually add and remove members of **static** groups (D7).

## Scope

1. Engine contracts:
   - `TagConfig` (`tag`: the contact tag rule `TagName`) for add / remove tag.
   - `GroupMembershipConfig` (`group_id`: new id kind `contact_group`, org-checked at live save;
     only **static** groups pass) for add to / remove from group — now available.
   - `WorkflowTargetConfig` (`workflow_id`: `WorkflowId`) for enroll in / remove from workflow
     (enrol loops already refused at live save, step 5).
   - Tag and group steps need `contacts.write` to go live (D5).
2. Group membership: `contacts.groups.service.set_static_membership` adds / removes one contact
   (idempotent, commits; another org's group → 404, a dynamic group → 400 — the step skips with
   the reason); `data_access.delete_member`, `filter_static_group_ids_in_org`,
   `bulk_upsert_members` returns how many rows were new.
3. `ContactGroupMember` declares the `(group_id, contact_id)` unique index migration 0066
   created — the test schema (built from models) lacked it, so the membership upsert failed there.
4. Editors: tag via `crm-tag-input` (one tag, the company's tag suggestions, new tags allowed);
   group via `crm-mobile-select` over static groups (member counts); workflow via
   `crm-mobile-select` over the company's workflows (not this one, not archived; status shown).
   A pick that's gone is named and blocks going live. Loading a graph moves the old `list_id` to
   `group_id`.
5. Lead Auto-Triage's tag step saved a `tags` list the engine never read; it now adds the
   `auto-triaged` tag.

## Tests

`test_tagging_actions.py` (add to a static group then remove, idempotent; dynamic group skipped;
another org's group skipped; tag / group steps go live once picked; a 65-char tag, the old
`list_id` and a variable as group are refused) · `test_action_availability.py` (group steps
available) · `test_org_refs.py` (every id kind has a filter) · `test_loop_guard.py`,
`test_lifecycle_actions.py` (`test_mark_converted` fails as before) · `ng build`, eslint,
prettier · manual: Add tag → pick "vip" or type a new tag; Add to group → pick a static group →
turn on → a new contact lands in the group; Enroll in workflow → pick another workflow.
