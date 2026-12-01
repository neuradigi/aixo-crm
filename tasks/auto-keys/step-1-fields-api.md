# Step 1 — Shared names/keys module + custom-fields API

## Goal

`POST /custom-fields` takes only a label. The server derives the key, keeps labels unique per
entity (including built-in fields), and the same rule holds on rename.

## Scope

1. New `API/src/app/shared/identifiers.py` (pure): `normalize_label`, `label_identity`,
   `key_from_label`, `pick_free_key` per README D2.
2. `custom_fields/schemas.py`: drop `field_key` from `CustomFieldCreate`; normalize
   `field_label` on create and update (D2).
3. `custom_fields/data_access.py`: `lock_entity_definitions(session, org_id, entity_type)` —
   `pg_advisory_xact_lock(hashtext(...))`.
4. `custom_fields/service.py`:
   - `create_user_field`: lock → read the entity's definitions (`list_fields_query`,
     hidden included) + built-in labels (`standard_fields.service.render_for_entity`,
     skipped when the entity has none) → D4 name check → derive + `pick_free_key` → insert.
   - `update_field`: when the label identity changes, the same lock + name check
     (excluding the field itself).
   - The existing `IntegrityError` → 409 stays as a backstop.

## Tests

Helper cases from README "Step 1" · create without a key derives `visa_expiry` and stores the
normalized label · case / spacing / zero-width duplicate → 409 · same label on another entity →
201 · "Email" on contact → 409 with the built-in message, "Alternate email" → 201 · "Visa-expiry"
after "Visa expiry" → `visa_expiry_2` · a sent `field_key` is ignored · rename onto another label
→ 409 · full edit payload with an unchanged duplicate label → 200 · PATCH never changes the key ·
two orgs, same label → same key. Existing custom-field tests updated to stop sending `field_key`.
