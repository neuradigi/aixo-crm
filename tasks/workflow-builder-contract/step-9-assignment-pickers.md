# Step 9 — Assignment pickers; role pools work; only members are picked

## Goal

"Assign to" steps (round robin, least loaded, specific person) are set up from pickers, save
what the engine runs, and only ever assign an active member of the run's company. Before: every
role pool crashed (`Role.organization_id` — the column is `org_id`), the editor saved
`pool_type` / `pool_value` / `specific_user_id` / an owner field the engine didn't know (so every
run skipped), and picked people were never checked against the org.

## Scope

1. Engine contract (`routing.py`):
   - `PoolRoutingConfig` (round robin, least loaded): `pool` = `{kind: "role", role_id}` |
     `{kind: "users", user_ids}` (`RoleId` / `UserId`, org-checked at live save) + `target`
     (`lead.assigned_to_id` | `contact.assigned_to_id`).
   - `SpecificUserConfig`: `user_id` (`UserId`) + `target`.
   - Draft may wait for the pick; live needs it. `required_permission = leads.reassign`
     (D5 — assigning an owner is a reassign).
2. Run time: `_resolve_pool` returns active members of the run's org only — a role via
   `users.data_access.list_active_member_uuids_in_role` (new; replaces the crashing query), people
   via `filter_active_member_uuids`; a role of another org or a person who left → `no_candidates`.
   Old text pools (`role:<name>`, `users:<csv>`) still resolve. The specific person must be an
   active member. Round-robin pointers are keyed per pool.
3. The org check (step 4a) now reads ids inside a union of row models — a role pool or a people
   pool (`actions._row_models`).
4. `GET /workflows/assignees` → the org's roles and active members, under `workflows.read`
   (building a workflow doesn't need roles / users read). Step 11 reuses it.
5. Editor: "Pick from" A role / These people (chips), or the person; "Set them as" lead / contact
   owner; a pick that's gone shows as such and blocks going live. Loading a graph drops the old
   editor's keys and the gallery's `role` / `fallback_role` (never read), keeps a typed person as
   `user_id` and maps the old owner names — so old drafts keep saving and ask for their pool.
6. Lead Auto-Triage's round robin drops `role` / `fallback_role`; its pool is picked before it
   goes live (D17). Installed copies are fixed the same way when opened.

## Tests

`test_routing_actions.py`: the 10 existing tests run again (their setup used the same wrong
`organization_id` column and old user columns) · a picked role assigns one of its members · a
role of another org assigns nobody · picked non-members are skipped · a specific person must be
a member · the org check sees ids in either pool kind · draft may wait for the pool, live may
not · old editor keys refused · the pickers list roles and active members only ·
`ng build`, eslint, prettier · manual: Round robin → A role → Sales → Set them as Lead owner →
turn on → a new lead is assigned to a Sales member.
