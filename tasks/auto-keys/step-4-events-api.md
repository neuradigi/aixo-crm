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
   - `list_date_field_catalog` accepts several entity types and an `include_hidden` flag
     (one batched read); `list_events` uses it to fill `schedule_field_label`
     (`Deleted field` when the ref no longer resolves).
4. Existing tests that send `event_key` updated.

## Tests

As README "Step 4".
