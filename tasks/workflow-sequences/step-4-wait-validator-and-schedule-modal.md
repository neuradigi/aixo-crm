# Step 4 — Wait steps save what they show; schedules use the org's timezone

## Goal

A Wait dropped on the canvas waits the hour it shows, not 60 seconds. Wait timing is checked on save
for both type spellings. The schedule modal defaults to the org's timezone, no longer offers the
confusing cron option for new schedules, and says plainly that a schedule is not per-customer.

## Scope

Backend
1. `workflows/constants.py` (new): `DELAY_WAIT_TYPES`, `EVENT_WAIT_TYPES`, `MIN_WAIT_SECONDS` (60),
   `MAX_WAIT_SECONDS` (30 days) — one source for the engine, the validator and the wait-for-event
   handler.
2. `graph.py` check 8: delay waits need `delay_seconds`, wait-for-event needs `max_wait_seconds`;
   a whole number of seconds, 1 minute – 30 days. Missing fails the live tier only (builder D16: an
   old Wait without it runs as 1 minute, no data migration); malformed / out of range fails both.
3. `engine.py`, `actions/flow_control.py`: use the shared names / cap (behaviour unchanged).

Frontend
4. `node-type-registry.ts`: optional `defaultConfig`; Wait = `{amount: 1, unit: 'hours',
   delay_seconds: 3600}`. `canvas-state.service.ts` `addNode` applies it.
5. `wait-editor`: always saves `amount`, `unit`, `delay_seconds` together; whole numbers, bounded
   1 minute – 30 days; a Wait with no saved duration shows "1 minute" plus a note to pick one (and
   is flagged as needing attention); plain-language summary ("Waits 3 hours, then continues.").
6. `schedule-config-modal`: cron offered only when editing a cron schedule; new subtitle; the open
   handler ignores later input changes (a late timezone can't wipe typed values).
   `workflow-canvas.page`: loads the org timezone (settings API) and passes it as `defaultTimezone`.

## Tests

`test_graph_validator.py`: out-of-range / malformed timing rejected in both tiers for all four type
spellings; a wait without a duration saves as a draft but not live; a valid wait passes live.
Frontend: prettier, eslint, `tsc --noEmit`, `ngc --noEmit` (templates).
