# Step 1 — The engine owns each step's contract

## Goal

Every step type has an engine-side contract (settings model, can-it-run, permission), saving
uses two tiers (draft vs live), live workflows can only contain steps the saver may use, and
the canvas can ask the engine for the list.

## Scope

1. `actions/__init__.py`: `ActionSpec` (factory, `config_model`, `available`,
   `unavailable_reason`, `required_permission`), `ActionConfig` base (`extra="forbid"`),
   `register_action(...)` keyword args, `get_spec`, `list_specs`.
2. `graph.py`: `validate_graph(..., live=)` / `validate_graph_with_db(..., live=)` — every
   non-trigger node checked against its spec (unknown / unavailable only fail live; config
   models: draft ignores missing values, unknown keys + wrong types fail both); send steps need
   a template only when live; dead `condition.*` checks removed.
3. `service.py`: live tier + `_ensure_step_permissions` on activate, on saving an active
   workflow and on rolling back an active one; `caller_role_id` threaded through
   `update_workflow`, `change_status`, `_transition_status_in_session`, `rollback_workflow`
   (`None` = system); `list_action_types`.
4. `exceptions.py`: `StepPermissionDenied` → 403 `step_permission_denied` in `router.py`.
5. `router.py`: `GET /workflows/action-types` (before `/{workflow_id}`); callers' role passed on
   patch / activate / rollback.
6. `schemas.py`: `GraphNode.label`; `ActionTypeOut`.

No step gets a model, an `available=False` flag or a permission yet — later steps add them.

## Tests

`tests/workflows/test_action_contract.py`: draft accepts missing values / live doesn't ·
unknown keys + wrong types fail both tiers · unavailable and unknown steps save as drafts but
can't go live · send without template only fails live · live graph needs every gated step's
permission; system callers skip · action-types rows (available, reason, permitted, defaults) ·
`test_graph_validator.py` unknown-type test split into live / draft.
