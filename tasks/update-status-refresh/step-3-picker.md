# Step 3 — Auto-send picker: rich rows, only sendable templates, live contact

## Goal

The auto-send dropdown lists only templates it can send, each with enough context to choose,
and explains what is hidden.

## Scope

1. `crm-mobile-select`: optional `MobileSelectOption.description` rendered as a muted one-line
   second row (interpolation only); search still matches the label.
2. Picker: drop templates with `auto_send_blocker`; option `description` =
   `<Category> · <language> · <first line of body_text>`; note under the dropdown
   "N templates hidden — they have fields auto-send can't fill" (none when 0); empty state when
   every template is hidden.
3. Picker inputs for the form's live phone / email, used by the "add a phone / email" check.
4. `TemplateRead` type gains `auto_send_blocker`; badge `REASON_TEXT` gains
   `template_needs_values`.

## Tests

Description renders and `<img onerror>` in it renders as text · search by label unchanged ·
blocked templates omitted, hidden-count note singular / plural / absent, empty state · live
phone unblocks the panel · badge shows the new reason text.
