# Step 5 — Custom-events screen, Log-event menu, trigger picker

## Goal

Creating, listing, firing and wiring a custom event never shows its key.

## Scope

1. `custom-events.page.{html,ts}`: remove the key input, hint and Key column; "Event name"
   first; toast subtitle, delete confirm and error copy use the name; the chip reads
   `Auto · {schedule_field_label}`.
2. `custom-events-api.service.ts`: create payload without `event_key`; list item gains
   `schedule_field_label`.
3. `log-event-button.component.ts`: drop the `custom.<key>` line.
4. `trigger-editor.component.ts`: custom events labelled `<name> (custom event)`; a stored
   `custom.*` trigger with no live event shows `Deleted event`.
5. Regenerate `shared/api-types/index.ts`.

## Tests

`ng build`, eslint, prettier pass. Manual per README "Steps 3 and 5".
