# Step 12 — Update field from a field picker; Move stage

## Goal

Update field picks one of the record's fields from a list and takes a value in an input that
fits the field's type. Move lead stage is a step you can add, with a stage picker and the lost
reason a Lost stage needs. What's saved is what the engine reads, and it's checked against the
company.

## Scope

1. Update field (`UpdateContactFieldConfig` / `UpdateLeadFieldConfig`):
   - `field_path` is one of the record's own fields (`RECORD_FIELDS`) or one of its custom
     fields (`custom_data.<key>`). `value` is what it's set to.
     - Contact: full name, email, phone, source.
     - Lead: budget, currency code, expected close date.
     - Left out: owner and contact links, tags (they have their own steps), the lead's source
       (where it came from), and its stage (Move stage does that).
   - The value must fit the field. Own fields are checked through the record's update schema;
     custom fields through the custom-field type rules plus the field's choices.
   - Text fields may hold `{{variables}}`, filled in when the step runs; other field types
     may not.
   - At live save, the custom field must be one of the company's (shown on its forms), and the
     value must fit it. This is one query for every Update field step together.
   - Needs `contacts.write` or `leads.write` to go live (D5).
   - At run time it's still as wide as before (D1), so steps saved earlier keep running.
2. Move lead stage (`MoveStageConfig`):
   - `pipeline_stage`: a stage key of the company's leads pipeline.
   - `lost_reason`: one of the leads lost reasons; "Other" needs `lost_reason_other`.
   - At live save, the stage must exist, and a Lost stage needs a reason.
   - It runs like a card drag (status, won / lost stamps, `lead.status_changed`). It now also
     passes the written "other" reason on, which it dropped before.
   - Needs `leads.write`.
3. Pickers:
   - `GET /workflows/record-fields?entity=contact|lead`: the record's own fields, then its
     custom fields, with type and choices.
   - `GET /workflows/lead-stages`.
   - Both use the workflows permission, so building a workflow doesn't need pipelines or
     custom-fields access.
   - `leads.service.list_lead_stages` was added. The pipeline and custom-field lookups take an
     optional `org_id`, so these reads filter by company explicitly.
4. Canvas:
   - Update field editor:
     - Field picker, grouped into the record's fields and custom fields.
     - Value input by type: text (variables allowed), number, date, date-time, yes / no,
       a choice, or several choices.
     - Changing the field clears the value.
     - A field that's gone is named and blocks going live.
   - New Move lead stage step: stage picker (Won / Lost marked), plus the lost reason (the
     leads module's list, now exported) and its words for "Other".
   - Loading a graph moves the first editor's `field_key` to `field_path` and drops
     `value_source`, which the engine never read.
   - Empty values are left out of the config, so a half-built step still saves as a draft.
     This also applies to the step 11 editors' titles.
5. Lead Auto-Triage:
   - Its "Stamp lead" and "Sync contact owner" steps saved a `fields` map the engine never
     read. They also set fields a workflow can't set (owner, status, a field that doesn't
     exist).
   - Both were removed, because the routing step already assigns the lead. Routing now goes
     straight to the tag step.

## Tests

Backend tests are written but **not run yet**. The user will run them in the later full
regression.

- `test_update_field_and_stage.py`:
  - fields a workflow can't set, and the old keys, are refused;
  - a variable goes into a text field but not a number;
  - a half-built step saves only as a draft;
  - "Other" needs words;
  - going live checks the custom field (another company's, a choice it doesn't have, the
    wrong type) and the stage (unknown, Lost without a reason);
  - the pickers list the company's fields and stages;
  - moving to Lost keeps the written reason.
- `test_system_default.py`: Auto-Triage has no stamp steps.
- Frontend: `ng build`, eslint and prettier are clean.
- Manual:
  - Update contact field → pick a custom choice field → pick a value → turn on → the
    contact gets it.
  - Move lead stage → pick Lost → a reason is asked for.
