# Step 1: Ingest fixes and Meta ad details

**Goal:** Meta and Google leads are never lost to a mapping error. Meta leads carry the real
campaign / ad set / ad ids and names when Meta returns them. Every target the mapping editor offers is
applied. AI-assistant lead capture stops crashing.

Track: [README](README.md) · Layer: backend · Migration: none

## Changes

1. **Meta webhook ids**: [`integrations/meta/webhook.py:220-227`](../../API/src/app/core/integrations/meta/webhook.py#L220)
   - Pass `adgroup_id` as `adset_id` and `ad_id` as `ad_id`.
   - Stop writing `adgroup_id` into `campaign_id`.
2. **Graph fetch**: [`meta/tasks.py:469-508`](../../API/src/app/core/integrations/meta/tasks.py#L469)
   - Request `id,created_time,field_data,form_id,ad_id,ad_name,adset_id,adset_name,campaign_id,campaign_name,is_organic`.
     No `platform`: it is not a documented Lead field, and an unknown field fails the request.
   - On a Graph permission / unknown-field error (OAuthException codes 10, 100, 200), retry once with
     `id,created_time,field_data`.
   - Return the extra fields alongside `field_data`.
3. **Attribution**: [`meta/tasks.py:401-413`](../../API/src/app/core/integrations/meta/tasks.py#L401)
   - Store `external_form_id, external_lead_id, page_id, ad_id, ad_name, adset_id, adset_name, campaign_id, campaign_name, is_organic`.
   - Omit keys that are absent. Graph values win over webhook values.
4. **One mapping applier** shared by Meta and Google.
   - New helper `integrations/lead_intake.py`: pure `apply_mapping(mapping, answers, *, contact_custom_keys, lead_custom_keys) -> MappedIntake`,
     plus `ingest_mapped_lead(...)`, which finds or creates the contact and calls `ingest()`.
   - The bulk importer's pure helpers (`split_custom_data`, `coerce_decimal`, `coerce_date`, stage lookup)
     move to `leads/imports/mapping_utils.py` and are reused, not copied.
   - `MappedIntake` holds `contact` fields (full_name, phone, email, source, notes, custom_data), `lead` fields (budget, expected_close_date, pipeline_stage, custom_data) and `unmapped` (key → value).
   - `custom_data.<key>` goes to the lead if the key is a lead field, to the contact if it is a
     contact field, to both if both define it, and to `unmapped` otherwise.
   - Budget is parsed as a Decimal (0 ≤ budget < 10¹²) and the date as ISO. A value that fails to parse goes to `unmapped`.
     An invalid phone or email is dropped to `unmapped` instead of failing the contact.
   - The workers load the two custom-key sets once per lead through the custom_fields service or
     DAL (one query each).
   - Mapped `lead.pipeline_stage` wins over the per-form stage only if it is a valid stage key.
     Otherwise the per-form stage is kept and a warning is logged.
   - `unmapped` is stored under `attribution.unmapped` (capped at 20 keys, 500 chars each).
5. **Meta and Google workers** ([`meta/tasks.py:258-310`](../../API/src/app/core/integrations/meta/tasks.py#L258),
   [`google/tasks.py:108,275,359-368`](../../API/src/app/core/integrations/google/tasks.py#L108))
   - Use `apply_mapping`. Delete the old per-worker mapping code.
   - Wrap the create in a handler that writes an `IntegrationDLQ` row (reason plus payload) for
     any exception other than an already-handled duplicate. Never swallow an exception silently.
6. **AI assistant source**
   - Add `ai_assistant = "ai_assistant"` to `LeadSource` ([`leads/models.py:58-85`](../../API/src/app/core/leads/models.py#L58)).
   - Add the label "AI assistant" to the frontend source lists:
     [`leads-api.service.ts:20-27`](../../APP/src/app/features/user/core/leads/leads-api.service.ts#L20),
     `lead-form-modal.component.ts:160-168` (display only, not selectable),
     `update-status-modal.component.ts:101-111`.

## Tests (`API/tests/integrations/`)

- `apply_mapping` splits custom keys by owner; an unknown key goes to `unmapped`; a bad budget goes to `unmapped`.
- The Meta worker stores `adset_id` from `adgroup_id`, plus campaign id / names from the Graph response.
- A Graph permission error retries with base fields, and the lead is still created.
- A contact-only custom field mapping creates the lead (no 422).
- A forced exception in create writes a DLQ row.
- Budget / close date / stage / contact.source mappings land on the records.
- The Google worker uses the same applier (one mapping test).
- `LeadSource("ai_assistant")` resolves.

## Report

- Include a SQL query listing leads whose `attribution->>'campaign_id'` came from the old
  `adgroup_id` bug: Meta leads created before deploy that have a `campaign_id` and no `adset_id`.
  This is for the owner's information; no data rewrite.
