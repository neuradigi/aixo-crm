# Step 1 — WhatsApp fill rule + Meta's stored copy

## Goal

A WhatsApp template auto-send can't fill can no longer be scheduled, is skipped with a clear
reason if it becomes unfillable later, and its preview says so.

## Scope

1. Migration `0248`: nullable `tbl_whatsapp_templates.meta_components` (JSONB) — Meta's raw
   `components` as of the last sync. Model column.
2. `sync_templates` stores `meta_components` on insert and update.
3. `conversations/service.py`: the WhatsApp fill set (paths `named_variable_data` provides) as a
   constant beside it, plus `is_whatsapp_fillable(path)` (`contact.custom_data.*` allowed).
4. `meta_variables.whatsapp_fill_problem(...)` — pure: numbered body slot · named variable not
   fillable · Meta body-slot count ≠ named count (when Meta's copy is known) · media header ·
   text-header variable · button other than quick-reply / phone / static URL · component other
   than header / body / footer / buttons. Linear regexes only. Returns the first problem or None.
5. `whatsapp/data_access.get_by_message_template_id` gains an optional explicit `org_id` filter.
6. `template_send_service.auto_send_blocker(session, org_id, template)` = status checks + fill
   rule → `template_needs_values`. `send_template_to_contact` and `stage_auto_send` use it; the
   WhatsApp preview sets `problem`.
7. `stage_auto_send`: same error code `auto_send_template_unavailable`, `reason`, and a specific
   message for `template_needs_values`. Sweep `REASON_TEXT` entry.

## Tests

Fill rule refuses a numbered slot, `{{lead.owner_name}}`, Meta 2 slots vs named 1, media header,
header variable, dynamic URL / OTP / copy-code buttons, carousel; allows contact / org /
`contact.custom_data.*` variables and quick-reply / phone / static URL buttons · sync stores
Meta's components · `auto_send_blocker` returns `template_needs_values` for an imported numbered
template and None for a named one · scheduling refuses it with the reason · the send skips it ·
WhatsApp preview sets `problem` · migration up + down.
