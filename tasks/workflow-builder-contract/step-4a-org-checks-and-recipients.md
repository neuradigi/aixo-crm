# Step 4a — Org checks on ids + run-time recipient scoping

## Goal

A workflow can't go live holding an id from another company (or a person who left), found
without a hand-kept list; and a send step can only reach staff who are active members of the
run's company.

Step 4 of the plan was split (size rule): **4a** here, **4b** import clears foreign ids.

## Scope

1. `actions/__init__.py`: `IdKind` (user, role, workflow, template) and the field types
   `UserId` / `RoleId` / `WorkflowId` / `TemplateId` (`Annotated[uuid.UUID, OrgRef(kind)]`);
   `iter_org_refs(config)` yields `(path, kind, id)` for single, optional, list and nested-row
   fields. Tag, stage, catalog-item, contact-group and custom-field kinds are added by the steps
   whose config first holds them (10, 12, 13) — each kind arrives with its filter.
2. `graph_service.py` (new, service layer): `validate_graph_with_db` moves here from `graph.py`
   (which is now pure, no SQL). Live tier only: every id from a modelled config — plus send
   steps' `template_id` until their model lands in step 14 — is checked with one query per kind
   (`ID_FILTERS`: users = active members via `filter_active_member_uuids`; roles, workflows,
   templates via new `filter_*_ids_in_org` DAL reads). Failure names node and field:
   `node 'n1' ('…') roles[0]: not found in this organization`. Drafts keep ids that are gone
   (person left, template deleted); they can't go live until fixed. The template-row check used
   to run on drafts too; it is now live-tier like the rest (D2).
3. `recipients.py`: `user.email` (explicit id or workflow creator) and `lead.owner` (payload
   snapshot, lead, or contact's lead) only resolve to an **active member of the run's org** —
   users aren't org-scoped rows, so before this a forged / stale id reached anyone. Through the
   users DAL (`filter_active_member_uuids` + `get_user_by_uuid`), replacing two raw queries.

Run-time reads of org-owned records (leads, contacts, …) are already limited to the run's org:
the engine sets the request context to `run.org_id` while a step runs and the ORM tenant filter
(`shared/orm.py`) adds `org_id = …` to every select on a `TenantScoped` model. Users, roles and
memberships are not `TenantScoped` — hence item 3, and the D12 / D18 work in steps 9 and 11.

## Tests

`test_org_refs.py` (finding ids; every kind has a filter; foreign user / role / workflow /
template / nested-row id rejected live, naming the field; own ids pass; drafts keep gone ids) ·
`test_recipients.py` (outsider via config id and via payload owner → nothing; existing tests now
seed real members) · `test_action_contract.py`, `test_action_availability.py`,
`test_graph_validator.py`.

## Found, not in this track

`core/automation/recipients.py` has its own copy of the user-email lookup with the same gap (no
membership check). Automation is a separate module; recorded for the follow-ups list.
