# Step 4 — Custom-events API

## Goal

`POST /custom-events` takes only a name. The server derives the key (never reusing a deleted
event's key, never a reserved prefix), keeps live names unique, and never surfaces the key in
user-facing text.

## Scope

1. `custom_events/schemas.py`: drop `event_key` from `CustomEventCreate`; normalize `name` on
   create and update; `CustomEventListItem.schedule_field_label: str | None`.
2. `custom_events/data_access.py`: `lock_org_events(session, org_id)` advisory lock.
3. `custom_events/service.py`:
   - `create_event`: lock → `list_events(include_deleted=True)` → D4 check against live names →
     `key_from_label(..., fallback="event", reserved_prefixes=_RESERVED_KEY_PREFIXES)` +
     `pick_free_key` over all keys → insert; `IntegrityError` → 409.
   - `update_event`: name identity change → lock + check (live, excluding itself).
   - `list_for_workflow_picker`: fallback description uses the name.
   - The catalog's entry builder is split out (`_date_field_entries`); `list_events` runs it
     over one batched custom-field read (hidden included) to fill `schedule_field_label`
     (`Deleted field` when the ref no longer resolves).
   - `get_event_by_key` (DAL) is removed — its only caller was the old explicit-key check.
4. `shared/identifiers.clean_label` replaces the private `_clean_label` in
   `custom_fields/schemas.py`; a bare reserved word (`Lead`) also gets the `event_` prefix.
   No existing test sent `event_key`.

## Tests

As README "Step 4".
