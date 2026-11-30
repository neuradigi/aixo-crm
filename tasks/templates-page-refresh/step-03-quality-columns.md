# Step 3 — Template quality columns

## Goal

Each WhatsApp template can hold Meta's quality rating with the time it was measured, and a
rating from an earlier submission can never sit on a new one.

## Scope

1. Migration `0249`: nullable `tbl_whatsapp_templates.quality_score` (`String(16)`) and
   `quality_updated_at` (timestamptz). Model columns in `whatsapp/models.py`.
2. `templates/schemas.py` — `WhatsAppExtensionRead.quality_score` and `quality_updated_at`
   (output only; `WhatsAppExtensionPayload` unchanged, `extra="forbid"` keeps it out).
3. `templates/service.py` `_load_read_extras` fills them.
4. Clear both columns: `templates/sync.py` `prepare_resubmit`, and `whatsapp/templates_service.py`
   `submit_for_approval` whenever it sets or changes `meta_template_id`.

Writers that set a score arrive in Step 4.

## Tests

Migration up + down · `prepare_resubmit` clears the score · a submission that changes
`meta_template_id` clears it · a create/update payload with `quality_score` → 422 · single GET
and list expose `whatsapp.quality_score`.
