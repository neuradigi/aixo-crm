# Step 6: WhatsApp step: phone check, message rows, delivery status, lead variables

**Goal:** a workflow WhatsApp send checks the number first, appears in the inbox like any other
template send, records delivered / read / failed, and can use lead fields in the template.

Track: [README](README.md) · Layer: backend + frontend · Migration: yes (`tbl_messages`)

## Backend (as built)

1. **Phone check.** The recipient is reduced to digits with
   `integrations/whatsapp/block_list.normalise_phone`. It must be 8–15 digits, else the step is
   skipped with `invalid_phone`.
2. **Message row: reused, no extraction.** `conversations.service.send_template_message`
   already accepts `user_id=None` (the chatbot uses it).
   - When the recipient is the run's own contact, the step calls `start_conversation`, then
     `send_template_message`, with `extra_payload={author: workflow, workflow_id, workflow_run_id}`.
     That covers the block list, approval, variables, the message row and audit.
   - `step_run.payload.message_id` records it.
   - A send to anyone else (lead owner, a typed-in number) keeps the direct adapter path and
     gets no inbox row.
3. **Failed status.**
   - Migration `0260_message_failed_status`: `tbl_messages.failed_at` + `failure_reason`.
   - `apply_channel_status_to_message` stores Meta's `failed` (error title) once; later statuses
     never clear it.
   - The status webhook passes the error through.
   - The message read schema exposes both fields.
4. **Lead variables: not built, waiting on the owner.** The WhatsApp fill rule is shared with
   Update Status auto-send and the template pickers, so lead variables need a lead-aware rule in
   several places: the send step, the save check, the templates list API, the picker, and
   `send_template_message`. That's about 10 more files.
5. **Run history.** `get_run_detail` adds `message: {status, failure_reason}` per step, loaded in
   one query (`conversations.data_access.list_messages_by_ids`).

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
