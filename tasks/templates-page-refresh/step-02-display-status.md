# Step 2 — `display_status` + list / counts filters

## Goal

The API can list and count templates by one merged status, so the page can show AiSensy-style
status tabs with channel counts.

## Scope

1. `templates/models.py` — `TemplateDisplayStatus` enum (`draft`, `in_review`, `not_submitted`,
   `pending`, `approved`, `rejected`, `paused`, `archived`) and
   `MessageTemplate.display_status` as a `hybrid_property` (Python getter + SQL `CASE`)
   implementing the README Decision 2 table in order. No migration (never stored).
2. `templates/schemas.py` — `TemplateRead.display_status` (output only; not in create/update).
3. `templates/data_access.py` — one `_apply_list_filters(stmt, *, org_id, channel, internal_status,
   external_status, is_active, q, display_status)` used by `list_templates` (total + page queries,
   replacing the duplicated WHERE) and `count_templates_by_channel`. List LEFT JOIN gains
   `WhatsAppTemplate.org_id == MessageTemplate.org_id`.
4. `templates/service.py` + `router.py` — `GET /templates` accepts `display_status: list[...]`;
   `GET /templates/counts` accepts `display_status: list[...]` and `q`. Without them: today's
   behaviour (`include_archived` kept).
5. List rows populate `whatsapp` (`WhatsAppExtensionRead`) from the joined WA row — no new query.
6. Layering: the router's `latest_reviews_for_templates` DAL call goes through the service, and
   `_load_read_extras` reads the WA row through `whatsapp/data_access`.

## Tests

Every channel-kind (WhatsApp / email) × internal × external combination returns the table's
`display_status` from the DB · `?display_status=draft&display_status=not_submitted` returns
exactly those rows · `/counts?display_status=approved&q=x` equals the list total per channel ·
list and counts without the new params equal today's results · list rows carry
`whatsapp.category` / `header_type` with the same query count as before · a WA row whose
`org_id` differs never joins · `display_status` rejected in create/update payloads.
