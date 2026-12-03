# Step 6: WhatsApp step: phone check, message rows, delivery status, lead variables

**Goal:** a workflow WhatsApp send checks the number first, appears in the inbox like any other
template send, records delivered / read / failed, and can use lead fields in the template.

Track: [README](README.md) · Layer: backend + frontend · Migration: yes (`tbl_messages`)

## Backend

1. **Phone check.** In [`workflows/actions/send.py`](../../API/src/app/core/workflows/actions/send.py#L513)
   `_send_whatsapp`, after recipient resolution:
   - Normalise and validate with the existing helper. Prefer
     [`chatbots/validators.validate_phone`](../../API/src/app/core/chatbots/validators.py#L74);
     fall back to `integrations/whatsapp/block_list.normalise_phone`. No new phone parser.
   - The result must be 8–15 digits. If not, skip with reason `invalid_phone` (the run continues).
2. **Message row**
   - Extract the part of [`conversations/template_send_service.py`](../../API/src/app/core/conversations/template_send_service.py#L191)
     that finds or creates the conversation and inserts the outbound template `Message`
     (external id, rendered body, `sent_at`) into one conversations service function, e.g.
     `record_outbound_template(session, *, org_id, contact_id, lead_id, template, body, channel_message_id, sender_user_id=None)`.
   - `send_template_to_contact` calls it (no behaviour change).
   - The workflow send calls it after a successful adapter send. `sender_user_id` is `None` for
     system sends; check the Message model allows that, and allow it if not.
   - Store `message_id` in `step_run.payload`.
3. **Failed status**
   - Migration `0260_message_failed_status` (or the next free number): `tbl_messages` gains
     `failed_at timestamptz NULL` and `failure_reason text NULL`. The downgrade drops them.
   - [`conversations/service.apply_channel_status_to_message`](../../API/src/app/core/conversations/service.py#L1637)
     sets both on a `failed` status (reason = Meta error title/code, truncated to 500 chars).
     Failed is terminal: a later delivered/read doesn't clear it.
4. **Lead variables**
   - Pass the run's live lead (already loaded into the handler context for lead runs) into
     `resolve_named_body_to_positional_params`, so lead variables from the shared variable
     registry render (stage, budget, owner name, source).
   - Contact and org variables behave as today.
5. **Run history API:** the step-run read model returns `message_status` (`sent · delivered · read · failed`)
   plus `failure_reason`, joining messages by `payload.message_id` in **one** query per history page.

## Frontend

- Workflow run history, WhatsApp steps: a status pill showing Sent / Delivered / Read / Failed,
  with the reason in a tooltip. `invalid_phone` skips show "Skipped: invalid phone number".
- The inbox shows failed outbound messages with the existing error styling (if none exists, a
  small red "Failed" label under the bubble).

## Tests

- Phone "12" gives skip `invalid_phone`; "+91 98765 43210" sends.
- A successful send creates a `tbl_messages` row in the contact's conversation and sets `payload.message_id`.
- A failed status webhook sets `failed_at` + reason; a later read doesn't clear it.
- A template using a lead variable renders the live lead's stage.
- The lead auto-send path is unchanged (its existing tests pass).
- Migration up and down.
