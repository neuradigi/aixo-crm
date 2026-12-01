# Step 2 — Retired field keys

## Goal

A deleted custom field's key is never handed to a new field, so old values, tokens and
date-scheduled events never silently re-bind (README D5).

## Scope

1. Model `CustomFieldRetiredKey` in `custom_fields/models.py`: `tbl_custom_field_retired_keys`
   (`id`, `org_id` FK, `entity_type`, `field_key`, `retired_at`), unique
   `(org_id, entity_type, field_key)`, `TenantScoped`.
2. Alembic migration: create table + unique index + RLS; downgrade drops it.
3. `custom_fields/data_access.py`: `stage_retired_key(...)` (INSERT … ON CONFLICT DO NOTHING)
   and `list_retired_keys(session, entity_type)`.
4. `custom_fields/service.py`: `delete_field` stages the retired key in the same transaction;
   `create_user_field` adds retired keys to the taken set.

## Tests

Migration up + down · delete "Visa expiry" then create "Visa expiry" → `visa_expiry_2` · a key
retired on Lead doesn't affect Contact · a key retired in org A doesn't affect org B.
