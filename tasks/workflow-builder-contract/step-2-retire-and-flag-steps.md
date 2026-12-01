# Step 2 — Delete placeholders, flag steps that can't run yet

## Goal

The engine no longer registers steps that never did anything, and every step that can't work
yet is marked unavailable with a reason users can read — without changing what already-saved
workflows do.

## Scope

1. Delete `record.create_quote`, `record.create_order`, `lifecycle.block_contact`,
   `lifecycle.archive_contact` (handlers, registrations, contact-required entries, tests).
2. `available=False` + reason: `send.slack`, `send.facebook`, `send.instagram`, `send.push`,
   `tagging.add_to_list`, `tagging.remove_from_list`, `tagging.set_lead_score`,
   `routing.territory`, `routing.skill`, `lifecycle.enroll_in_sequence`,
   `lifecycle.remove_from_sequence`, `flow_control.log_internal_note`. Still registered, so
   saved steps keep running; the live tier refuses them.

## Tests

`tests/workflows/test_action_availability.py`: placeholders gone · each unavailable step has a
reason and stays registered · core steps stay available · every gallery and preset graph passes
the draft tier.
