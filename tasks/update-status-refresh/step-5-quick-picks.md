# Step 5 — Quick picks: type chips, date presets, phone jump

## Goal

Scheduling the next follow-up takes two clicks for the common cases.

## Scope

1. `crm-mobile-datetime`: optional `presets` input (label + function of now), rendered as chips
   under the field, clamped to `min`. Update Status opts in with `In 2 h`, `Tomorrow 10:00`,
   `In 3 days`, `Next week`.
2. Follow-up type as icon chips (`.chip` / `.chip-active`) bound to `next_follow_up_type`.
3. Auto-send "Add a phone number / email" button: expands Contact and focuses the field; for a
   shared contact shows the contacts-page link instead.

## Tests

Type chip sets `next_follow_up_type` · each preset sets the expected local time and never below
`min` · other `crm-mobile-datetime` consumers render no presets · phone jump expands + focuses,
shared contact shows the link.
