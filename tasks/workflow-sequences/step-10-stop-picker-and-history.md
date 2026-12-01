# Step 10 — "Stop this sequence when…" picker, run-history reasons, pause wording

## Goal

Owners can choose a workflow's stop rules on the canvas, see why each run ended or was held, and
know that pausing holds people rather than dropping them.

## Scope

1. `workflows/stop-rules.ts` (new): the rule options (mirror of `stop_rules.py`, with a `goal`
   flag), `stopRulesFor(eventType)` (lead / invoice options only for lead / invoice triggers; never
   the trigger's own event), `allowedStopRules`, `endReasonLabel`, `skipReasonLabel`.
2. `canvas-state.service.ts`: workflow-level `stopRules` (loaded with the workflow, marks the
   canvas dirty, not part of undo); `triggerEventType()`.
3. `trigger-editor`: "Stop this sequence when…" checkboxes under the re-enrolment rule, showing only
   options that fit the picked event.
4. `workflow-canvas.page.ts`: save / create send `stop_rules` filtered to what fits the current
   trigger; pause toast: "No one new enters, and in-progress sequences are held until you resume."
5. Run history drawer + run detail page: "Held: workflow paused", the end reason ("Goal: lead won",
   "Stopped: replied", "Stopped: workflow archived", …), friendly skip reasons ("Held for quiet
   hours — sent when they end", "Skipped: the same message already went to this person today").
6. Backend: `WorkflowRunRead.end_reason`.

Not done here (moved to the follow-ups list in the README): the warning on saving an active workflow
that removes a step people are waiting on.

## Tests

Owner asked for speed — no new tests. Checks: prettier, eslint, `ngc --noEmit`, ruff.
