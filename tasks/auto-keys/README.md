# Auto keys — users name things, the server makes the key

**Goal:** a user creating a **custom field** or a **custom event** types only a human name
("Visa expired"). The server derives the stable machine key (`visa_expired`) itself, and
the key is never shown on any screen of either feature.

**Why:** today both create forms put a snake_case "key" input *before* the name, with a
regex error message ("Lowercase snake_case starting with a letter"). Users don't know what
a key is, type a sentence, hit the error, and give up.

**Scope:** custom fields + custom events only (user decision, 2026-12-01). Other places
that make users type keys, paths or UUIDs are listed under *Not in this track* and will be
proposed as a follow-up.

---

## Current state (verified in code, 2026-12-01)

| Surface | What the user sees today |
|---|---|
| Custom field form — `APP/.../core/custom-fields/field-form.component.html:18` | "Field key" input first, placeholder `e.g. preferred_wood_type`, regex error; then "Label shown to users" |
| Custom fields list — `custom-fields.page.html:104,125` | "Key" column in monospace |
| Delete-field modal — `custom-fields.page.html:185-215` | `(preferred_wood_type)` next to the label; pack warning names the key; says "Removes … all existing values from records", which the backend does not do |
| Custom event form — `APP/.../settings/custom-events/custom-events.page.html:34-59` | "Event key *" first, placeholder `visa_expired`, hint "Publishes as custom.your_key"; then "Display name *" |
| Custom events list — `custom-events.page.html:318,365` | "Key" column showing `custom.visa_expired`; "Auto · visa_expiry_date" chip shows the raw date-field key |
| Custom event toasts / confirm — `custom-events.page.ts:393,421,449` | `custom.<key>` in the toast subtitle, delete confirm body, and 409/422 error copy |
| Contact "Log event" menu — `APP/.../core/contacts/log-event-button.component.ts:99` | `custom.<key>` under each event name |
| Workflow trigger picker — `APP/.../workflows/canvas/editors/trigger-editor.component.ts:101,109` | Custom events as `Visa expired (custom.visa_expired)`; an event deleted after the workflow was saved shows as the raw `custom.visa_expired` |
| Workflow trigger catalog — `API/.../custom_events/service.py:552` | Default description "Fires when staff logs 'visa_expired' on a contact." |

Backend:

- `CustomFieldCreate.field_key` is **required** (`API/src/app/core/custom_fields/schemas.py:48`),
  pattern `^[a-z][a-z0-9_]{1,49}$`. Unique on `(org_id, entity_type, field_key)`. The only
  user create path is `create_user_field`; packs/seeds use `create_managed_field`.
  Definitions are **hard-deleted**; `custom_data` values on entity rows are **not** purged.
- `CustomEventCreate.event_key` is **required** (`API/src/app/core/custom_events/schemas.py:67`),
  pattern `^[a-z][a-z0-9_]{0,63}$` (also a DB CHECK). Unique on `(org_id, event_key)`
  **where `deleted_at IS NULL`** — events are soft-deleted. `create_event` rejects 12
  reserved prefixes (`service.py:64`) and does check-then-insert with no `IntegrityError`
  catch.
- Both tables are `TenantScoped` with RLS (`custom_events` via migration `0226`).
  The tenant setting is re-applied on every transaction by the `after_begin` hook in
  `shared/db/__init__.py`.
- Built-in ("standard") fields are not rows in `custom_field_definitions`; they come from
  `core/standard_fields/registry.py` plus per-org label overrides, rendered by
  `standard_fields.service.render_for_entity`.
- Nothing outside the app consumes either key today: `core/public_ingest/ingest/` (the
  planned `POST /events/track`) is an empty package.

---

## Decisions

**D1. The server derives the key. The create API no longer accepts one.**
`field_key` is removed from `CustomFieldCreate`; `event_key` from `CustomEventCreate`.
The service derives the key from the name. One create path, one rule set — an explicit key
could otherwise re-claim a deleted event's key and re-arm dead workflows (reviewers:
attacker #3, architect #6, absence #2). Packs and seeds keep `create_managed_field` with
explicit keys. A stale browser tab that still sends a key has it ignored (Pydantic default),
and the derived key is used.

**D2. One shared pure module for names and keys** — new `API/src/app/shared/identifiers.py`
(no DB, no framework imports; precedent: `shared/validators.py`):

- `normalize_label(text)` — NFKC; every whitespace char → space; drop other control /
  format characters (Unicode `Cc`, `Cf`: zero-width, bidi overrides); collapse runs of
  spaces; trim. Applied to the **stored** name and to every comparison.
- `label_identity(text)` — `normalize_label(text).casefold()`. The one comparison form.
- `key_from_label(label, *, fallback, max_length, reserved_prefixes=())` — NFKD → drop
  non-ASCII; lowercase; runs of non-`[a-z0-9]` → `_`; trim `_`. If the result is empty,
  starts with a digit, is shorter than 2 chars, or would start with a reserved prefix once a
  `_N` suffix is added, prefix it with `fallback` (`""` → `field`, `2nd phone` →
  `field_2nd_phone`, `X` → `field_x`, `Lead lost` → `event_lead_lost`, `Lead` → `event_lead`).
  The prefix is added **before** the length cap.
- `clean_label(text, *, max_length)` — `normalize_label` for Pydantic validators; raises when
  nothing visible is left. Used by both modules' create/update schemas.
- `pick_free_key(base, taken, *, max_length)` — `base`, else `base_2`, `base_3`, …; the base
  is re-truncated for each suffix's real length, so `_100` and `_1000` still fit.

Length caps and fallbacks are passed in by each module from its own constants. Two keys
derived from names with the same `label_identity` are always identical, so the name check
(D4) is never looser than the key rule. The five existing private slug helpers (pipelines,
embed, catalog, tenants, real-estate property) are **not** migrated here — logged as a
follow-up.

**D3. Collisions get a number.** The service reads the keys already in use with the
existing DAL reads — `custom_fields.list_fields_query(include_hidden=True)` and
`custom_events.list_events(include_deleted=True)` — plus retired field keys (D5), and calls
`pick_free_key`.

**D4. Names are unique, because the name is now the only thing users see.**
- Custom field labels: unique per org + entity across all sources (user / system / pack)
  **and against the entity's built-in field labels** (with org overrides). "Email" on
  Contact is blocked; "Alternate email", "Email 2", "Secondary phone" are fine.
- Custom event names: unique among the org's **live** events.
- Compared with `label_identity`. Checked on create **and** on rename. A save that keeps the
  field's own label (same identity) is never blocked, so orgs that already hold duplicate
  labels can still edit those fields.
- Errors (409): `A built-in field called "Email" already exists. Try a different name, like "Alternate email".` /
  `A field called "Visa expiry" already exists.` / `An event called "Visa expired" already exists.`
- The error text is plain text; Angular renders every interpolated string escaped.

**D5. A deleted key is never handed out again** (user decision, 2026-12-01).
- Events: the taken set includes soft-deleted rows, so re-creating "Visa expired" yields
  `visa_expired_2` and workflows still subscribed to `custom.visa_expired` stay dead.
- Fields: new table `tbl_custom_field_retired_keys (org_id, entity_type, field_key)` with RLS.
  `delete_field` writes a row in the same transaction; derivation adds those keys to the taken
  set. Old `custom_data` values, template tokens, chatbot `save_to` paths and date-scheduled
  events that pointed at the deleted field stay disconnected instead of silently re-binding.
- HubSpot behaves the same way: a deleted property's internal name stays reserved
  ([community](https://community.hubspot.com/t/deleted-custom-property-internal-name-still-reserved/160300),
  [90-day reuse](https://community.hubspot.com/t5/APIs-Integrations/Reuse-internal-property-name-90-days-after-deleted/td-p/350639)).
- No restore action is built. Retired keys are kept forever (one short row per deleted field).

**D6. Derived event keys never hit a reserved prefix** — handled inside `key_from_label`
(D2): "Lead lost" → `event_lead_lost`. `event_` is not itself reserved.

**D7. Keys never change after creation** — unchanged. The update schemas don't contain the
key, and a test pins it.

**D8. The key disappears from every screen of both features:**
- Field form (add + edit), field list column, delete-field modal. The modal's false claim
  "removes all existing values" becomes "Removes the field from every form. This cannot be undone."
- Event form, event list column, toast, delete confirm, error copy; "Display name" becomes "Event name".
- Contact Log-event menu: names only.
- Workflow trigger picker: custom events read `Visa expired (custom event)`; a workflow
  whose event was deleted shows `Deleted event`. Built-in events keep `(lead.created)`
  for now (see *Not in this track*).
- Workflow catalog fallback description uses the event name.
- The "Auto · …" chip shows the date field's label via a new `schedule_field_label` on
  list items. It reuses the picker catalog's entry builder (`_date_field_entries`, split out
  of `list_date_field_catalog`) over one batched read of the entities' custom fields, hidden
  ones included. If the field no longer exists, the label is `Deleted field`.

**D9. Migration:** only the new retired-keys table (D5). Existing fields and events keep
their keys. Nothing is renamed or backfilled. Fields deleted **before** this track are not
in the retired list.

**D10. Concurrency.** Create and rename take a transaction-scoped advisory lock — per
org + entity for fields, per org for events — before reading the taken keys and names.
This is the pattern already used in `core/conversations/service.py:1132`
(`pg_advisory_xact_lock(hashtext(:key))`), here issued from a DAL function. Two people
saving the same new name at the same time are serialized: the second sees the first's row
and gets the D4 409. Renames are covered by the same lock. The existing
`IntegrityError` → 409 catch stays as a backstop (a pack install is not under the lock),
and custom events gain that catch.

### Benchmark

| Product | How the key is made | Shown to users? | Deleted key reused? |
|---|---|---|---|
| HubSpot properties | Derived from the label: lowercased, punctuation/spaces → `_`; locked after create ([KB](https://knowledge.hubspot.com/properties/create-and-edit-properties), [community](https://community.hubspot.com/t5/Tips-Tricks-Best-Practices/Internal-Values-Formatting/m-p/819821/highlight/true)) | Visible in the property editor | No — reserved ([community](https://community.hubspot.com/t/deleted-custom-property-internal-name-still-reserved/160300)) |
| HubSpot custom events | `pe{HubID}_{name}` derived from the name ([dev docs](https://developers.hubspot.com/docs/api-reference/latest/events/send-event-data/guide)) | Visible in event details (the API needs it) | — |
| Zoho CRM | API name derived from the label (`Customer Type` → `cf_customer_type`); not editable ([Zoho](https://help.zoho.com/portal/en/community/topic/were-revamping-how-you-name-custom-fields)) | Visible in field settings | Users report deleted labels blocking re-creation ([Zoho](https://help.zoho.com/portal/en/community/topic/deleting-unused-fields-from-layout-doesnt-allow-us-to-create-new-fields-of-the-same-type)) |
| Pipedrive | Random 40-char hash ([API docs](https://pipedrive.readme.io/docs/core-api-concepts-custom-fields), [KB](https://support.pipedrive.com/en/article/custom-fields)) | Hidden; "Copy API key" in a row menu | No — hashes never repeat |

**Deliberate difference:** all three still let a developer find the key. We hide it
completely (user decision, 2026-12-01; the architect reviewer argued for a copyable line in
the edit view and was overruled). Nothing outside the app consumes these keys today. When
the public `POST /events/track` ships (`tasks/custom-events/` step 7a/14), that track must
add a developer-facing "internal name" display — logged under *Dependencies*.
We derive readable keys (HubSpot/Zoho) rather than hashes (Pipedrive) because keys appear
inside merge tokens like `{{contact.custom.visa_expiry}}` in template bodies.

---

## Cases

- **A creates "Visa expiry" on Contact, then B creates "Visa expiry" on Contact** → B gets the D4 409. On Lead it is allowed (keys and names are per entity).
- **A and B submit "Visa expiry" at the same instant** → the advisory lock serializes them; B sees A's row → 409.
- **A renames field X to "Budget" while B creates "Budget"** → same lock; the second one gets 409.
- **"Visa  EXPIRY" or "Visa ex​piry" (zero-width space) after "Visa expiry"** → same `label_identity` → 409.
- **"Visa-expiry" after "Visa expiry"** → different names, same key base → `visa_expiry_2`.
- **"Budget" renamed to "Max budget", then a new "Budget"** → `budget` held by the renamed field → `budget_2`.
- **Field "Visa expiry" deleted, then re-created** → `visa_expiry` is retired → `visa_expiry_2`; old values, tokens and date-scheduled events stay disconnected.
- **Event deleted, then re-created with the same name** → `visa_expired_2`; old workflows stay dead and show "Deleted event" in the trigger picker.
- **Custom field "Email" on Contact** → 409 (built-in clash). "Alternate email" → allowed.
- **Name in a non-Latin script ("वीज़ा समाप्त")** → key `field`, then `field_2`…; the label is stored and shown unchanged.
- **Name that is only digits ("2025")** → `field_2025`.
- **1000 fields whose names all reduce to `field`** → `field_1000`, still within 50 chars.
- **128-char name starting "Lead …"** → `event_lead_…` capped at 64 after the prefix.
- **Org already has two fields labelled "Notes"** → both stay; editing either without changing its name still saves.
- **Two orgs both create "Visa expired"** → both get `visa_expired` (taken sets are per org).
- **Pack installer / system seeds** keep explicit keys via `create_managed_field`, outside the lock and the name check. Packs are parked (Layer 2); noted.
- **Renaming a built-in field's label to match a custom one** (standard-fields tab) is not checked. Noted as a follow-up.
- **What is asserted by the caller?** `org_id` comes from the JWT (unchanged). The key is no longer caller-supplied. `entity_type` for fields is pattern-validated as today.
- **What grows?** Retired field keys: one row per deleted field, kept forever. Soft-deleted events: already kept forever today. Both are read per create only, scoped to one org (and one entity for fields).

---

## Tests (named before the code)

**Step 1 — shared module + custom-fields API**
- `key_from_label`: "Visa expired" → `visa_expired`; "Café Owner!" → `cafe_owner`; "2nd phone" → `field_2nd_phone`; "X" → `field_x`; "वीज़ा" → `field`; reserved prefix "Lead lost" → `event_lead_lost`; a 128-char "Lead …" name ≤ 64.
- `pick_free_key`: `{"budget","budget_2"}` → `budget_3`; a 50-char base at suffix 100 and 1000 stays ≤ 50.
- `label_identity`: "Visa  EXPIRY", "Visa ex​piry", "visa expiry" all equal "visa expiry".
- POST `/custom-fields` without a key → 201, `field_key == "visa_expiry"`; the stored label is normalized.
- Same label on the same entity (case / spacing / zero-width variants) → 409 naming the label; same label on another entity → 201.
- "Email" on contact → 409 with the built-in message; "Alternate email" → 201.
- "Visa-expiry" after "Visa expiry" → `visa_expiry_2`.
- A payload that still carries `field_key` → 201 with the derived key, not the sent one.
- PATCH renaming to another field's label → 409; PATCH sending the full edit-form payload with the unchanged label on a legacy duplicate → 200; PATCH never changes `field_key`.
- Two orgs creating the same label → both 201 with the same key.

**Step 2 — retired field keys**
- Migration up + down run clean.
- Delete "Visa expiry", create "Visa expiry" → `visa_expiry_2`.
- A retired key on Lead does not affect Contact; a retired key in org A does not affect org B.

**Step 4 — custom-events API**
- POST without a key, name "Visa expired" → 201 with `visa_expired`; "Lead lost" → `event_lead_lost`; "Lead" → `event_lead`.
- Create, delete, re-create "Visa expired" → `visa_expired_2`.
- A second live event with the same name (identity variants) → 409; the same name as a deleted event → 201.
- PATCH renaming to another live event's name → 409.
- Workflow catalog entry with no description → description contains the name, not the key.
- List item on a custom date field → `schedule_field_label` is that field's label (hidden fields included); on a system date field → its label; field deleted → `Deleted field`.

**Steps 3 and 5 — screens** (no frontend spec harness exists for these components)
- `ng build`, eslint and prettier pass.
- Manual: no key input or Key column; a duplicate name shows the 409 message inline; Log-event menu shows names only; trigger picker shows "(custom event)" and "Deleted event"; the chip reads "Auto · Visa expiry date".

---

## Steps

| # | Step | Files (approx.) |
|---|---|---|
| 1 | Shared names/keys module + custom-fields API: no key in create, derivation, unique names (incl. built-ins), rename check, advisory lock | `shared/identifiers.py` (new), `custom_fields/schemas.py`, `service.py`, `data_access.py`, 2 new test files, 3 existing test files |
| 2 | Retired field keys: table + migration + RLS; delete writes one; derivation skips them | `custom_fields/models.py`, migration, `data_access.py`, `service.py`, 1 test file |
| 3 | Custom-fields screen: no key input, column or modal mentions; honest delete copy; 409 inline | `field-form.component.{html,ts}`, `custom-fields-api.service.ts`, `custom-fields.page.html` |
| 4 | Custom-events API: no key in create, derivation (deleted keys + reserved prefixes), unique live names on create/rename, lock, `IntegrityError` catch, name-based catalog description, `schedule_field_label` | `custom_events/schemas.py`, `service.py`, `data_access.py`, `shared/identifiers.py` (`clean_label`), `custom_fields/schemas.py` (uses it), 1 new test file |
| 5 | Custom-events screen, Log-event menu, trigger picker | `custom-events.page.{html,ts}`, `custom-events-api.service.ts`, `log-event-button.component.ts`, `trigger-editor.component.ts` |

Order: 1 → 2 → 3 for fields; 4 reuses step 1's module; 5 depends on 4.

## Dependencies on other tracks

- **`tasks/custom-events/`** — its step 6 (key regex), step 13 (reserved-name inline
  validation) and step 14 ("How to fire" snippets with the key) predate this track. Steps
  6 and 13 are superseded by D1/D6. Step 14 is not built; when it is, it must add the
  developer-facing "internal name" display this track deliberately leaves out.
- **`tasks/variables-unification/`** — its planned stale-reference detector keys off deleted
  fields. D5 guarantees a deleted field's key never comes back, so a reference flagged
  stale stays stale.

## Not in this track (follow-up proposal)

- Pipeline stages: a non-Latin or duplicate name gets a 422 in key language (`core/pipelines/service.py:175-187`).
- Call outcomes derive their key in the browser (`call-outcomes-tab.component.ts:37`); move to the server.
- Fold the five private slug helpers into `shared/identifiers.py`.
- Built-in events still show `(lead.created)` in the trigger picker, and the workflow canvas trigger card reads
  `On custom.visa_expired` / `On lead.created` (`workflows/canvas/node.component.ts:246` — needs event names in
  the canvas); embed widget field picker, standard-fields tab, lead-import warning, CSV export headers and the
  variable picker still show keys.
- Field delete doesn't purge `custom_data` values.
- Built-in field rename isn't checked against custom labels.
- Workflow editors: typed dotted paths and raw UUIDs (template, workflow, user, group, team).
- Chatbot builder: typed `answers.*` / `contact.custom.*` variables.
- WhatsApp template name, contact-form Source free text, contact-group filter placeholder `walk-in` vs `walk_in`, chatbot Create-Lead source values.
- Store profile currency / timezone / locale typed by hand.
- `APP/.../core/shared/api-types/index.ts` is far behind the API (20.5k generated lines vs 49.8k
  today; only `ContactListItem` is read from it). Regenerate it as its own change — doing it
  inside steps 3/5 would be a ~30k-line unrelated diff. Custom fields and events use their own
  hand-written interfaces, so this track does not need it.
