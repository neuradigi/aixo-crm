# Step 2 — Email fill rule + `auto_send_blocker` on the template API

## Goal

Email templates referencing data auto-send doesn't have are refused like WhatsApp ones, and the
template API tells the picker which templates auto-send can use.

## Scope

1. `templates/render.py`: the set of paths `build_context` provides (with a lead) as a constant
   beside it, plus a pure check over the template's stored `variables` (subject + body + html);
   `contact.custom_data.*` / `lead.custom_data.*` count as fillable.
2. `auto_send_blocker` applies it to email templates → `template_needs_values`.
3. `TemplateRead.auto_send_ready: bool | None` + `auto_send_blocker: str | None` — output only;
   `None` = not worked out on this response. Filled on list (the WA extension row comes through the
   existing `rejection_reason` join — no extra query) and on single GET / create / update (where the
   WA extension is already loaded; `_load_wa_extension` → `_load_read_extras`).

## Tests

Email rule refuses `{{invoice.number}}` / `{{task.title}}`, allows `{{lead.title}}`,
`{{user.full_name}}`, `{{contact.custom_data.x}}` · `auto_send_blocker` uses it · list returns
the flag for WhatsApp and email rows with one query for the page · single GET returns it · the
field is absent from create / update request schemas.
