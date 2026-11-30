# Step 6 — WhatsApp account webhook dispatcher + quality webhook

## Goal

Meta's template-quality webhook updates Health, and every WhatsApp business-account webhook is
verified first, routed per entry to the right org, and never dropped because it wasn't first in
the payload.

## Scope

1. `whatsapp/webhook_service.py` — `handle_account_webhook(session, raw_body, signature, payload)`:
   - verify the signature with the platform secret **before any read**; in per-org-secret mode,
     route each entry and verify against that org's secret, skipping entries that fail;
   - for each `entry` (WABA id `entry.id`, time `entry.time`) → `find_org_by_waba_id`, set that
     org's context; for each change (max 1000 per payload) dispatch by `field`:
     `message_template_status_update` and `message_template_quality_update` →
     `apply_meta_snapshot(mode="status")` (numeric `message_template_id` stringified),
     `phone_number_quality_update` → existing `health_service.apply_webhook_quality_event`;
   - commit per entry, then `finish_snapshot`; unknown WABA / template / field → skipped,
     logged by id only.
2. `conversations/router.py` `_handle_whatsapp_webhook` — payloads whose changes carry these
   fields go to `handle_account_webhook`; the two inline branches and their extractors go.
   Response 200 unless the signature fails (403).

## Report must include

How to confirm the Meta app is subscribed to `message_template_quality_update` (App Dashboard →
WhatsApp → Configuration → Webhook fields) and a test payload to send from there.

## Tests

Signed quality webhook with numeric id stores the score · bad signature → 403 and no DB read ·
payload with entries for two orgs updates each in its own org · per-org-secret entry signed by
another org's secret is skipped · 1001 changes → 1000 applied · unknown WABA → 200 · status
event and phone-quality event still work (existing tests pass) · a payload with a status change
then a quality change applies both.
