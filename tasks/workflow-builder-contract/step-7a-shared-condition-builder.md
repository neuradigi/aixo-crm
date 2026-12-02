# Step 7a — Shared condition builder + field lists; trigger filters work

## Goal

A trigger's "only when…" filter is built from the event's real fields with dropdowns, and saves
in the shape the engine evaluates — today the canvas saves its own shape, which every save
(drafts included) rejects.

Step 7 was split: **7a** here; **7b** If/else on the same builder, the current lead's data in
branch checks, and the canvas's old builder deleted.

**D9 revised (owner, 2026-12-02):** the field lists and value lists are **reused** from the
Automations catalogue through its service instead of moved into `core/events` (~2,600 lines plus
the pack hooks); they move when Automations is removed. The Automations builder itself stays
untouched (manager directive: its code is retained) — the shared builder is a new component.

## Scope

1. Backend: `GET /workflows/condition-fields?event_type=` (fields: path, label, type, group, help)
   and `GET /workflows/condition-fields/values?event_type=&field=` (value lists: lead sources,
   stages, people, custom field options), `workflows.read`. The service reuses
   `automation.service.list_event_types_with_custom_fields` / `list_field_values` with the org's
   pack; a field without a value list → `[]`; an unknown field → 404 (`ConditionFieldNotFound`).
   Paths are relative to the event payload — the root trigger conditions are evaluated against.
2. `features/user/core/shared/condition-builder/`:
   - `condition-ast.ts` — the engine AST type and pure conversion: rules joined by `all` / `any`;
     "is empty" ↔ `is_null`, "is not empty" ↔ `not is_null`; values typed by field (numbers,
     yes/no, lists for "is any of"). A saved condition that isn't one level of rules
     (`fromAst` → `null`) is kept untouched.
   - `crm-condition-builder` — field picker grouped + searchable (`crm-mobile-select`), comparison
     per field type, value input per type (value dropdown, chip list via `pickToAdd`, yes/no,
     number, date); AND / OR toggle; a path not in the field list stays visible and flagged. The
     host passes the fields and a value loader — the builder calls no API.
3. Trigger editor uses it: fields reload when the event changes; conditions save as engine AST.

## Tests

`test_condition_fields.py` (lead.created fields and types; unknown event → none; value list;
no-list field → `[]`; unknown field → 404; the builder's shape validates and evaluates in the
engine) · `ng build`, eslint, prettier · manual: trigger "Lead created" → Add condition → Source
"is any of" Web form, Paid ad → save works (it failed before); reload shows the same rules; an
older trigger whose filter was saved by the old canvas shows "saved in a form this editor can't
show" with "Clear it and start again".
