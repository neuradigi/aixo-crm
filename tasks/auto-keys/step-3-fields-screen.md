# Step 3 — Custom-fields screen without keys

## Goal

Adding or editing a custom field shows only human words: name, type, choices, required,
hidden. No key anywhere on the page.

## Scope

1. `field-form.component.{html,ts}`: remove the key input, its validator and regex; the name
   input comes first ("Field name"); edit-mode subtitle no longer mentions the key.
2. `custom-fields-api.service.ts`: `CustomFieldCreate` without `field_key`.
3. `custom-fields.page.html`: drop the Key column (label takes its width); delete modal names
   only the label, pack warning drops the key, copy becomes "Removes the field from every
   form. This cannot be undone."
4. Regenerate `shared/api-types/index.ts` (`npm run generate:api-types`).

## Tests

`ng build`, eslint, prettier pass. Manual: add a field by name only; a duplicate name shows the
server's message inline; list, edit and delete show no key.
