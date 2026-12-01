# Steps 5 + 6 — "Days later at 10:00" and "until a date" Waits (backend + editor)

Done as one step at the owner's request (2026-12-01).

## Goal

A Wait can continue at a time of day ("3 days later at 10:00") or on a fixed date ("25 Dec, 10:00")
in the org's timezone, so every customer gets a sequence message at a sensible hour whenever they
joined.

## Scope

Backend
1. `workflows/local_time.py` (new, pure): `zone(name)` (invalid / empty → UTC, logged) and
   `at_local(day, time, tz)` → UTC instant, DST-safe (gap → later, overlap → first occurrence).
2. `workflows/wait_timing.py` (new, pure): modes `duration` (default) · `days_at_time` (`days` 0-30,
   `at_time` HH:MM, optional `weekdays` ISO 1-7) · `until` (`until_local` YYYY-MM-DDTHH:MM).
   `check(config, complete, today)` — shared by the validator (`complete = live`) — and
   `resume_at(config, now, tz, spread_minutes)`. `days_at_time` counts calendar days in org time;
   past today → next day; rolled to the next allowed weekday (≤ 7); per-run 0-14 min offset.
   `until` in the past → continue now; > 1 year ahead refused at save.
3. `graph.py` check 8: delay Waits checked by mode (unknown mode fails both tiers).
4. `engine.py`: parking on a Wait computes the resume time by mode; `days_at_time` / `until` read the
   org's timezone (one lookup, only for those modes); unusable settings stop the run with
   "Stopped: this Wait step …".
5. `compliance.py`: quiet-hours defer uses `local_time` (same results; DST-safe).

Frontend
6. `wait-editor`: "How long to wait" — For a set time / Days later, at a set time / Until a date and
   time. Switching mode clears the previous mode's keys. Days later (0-30) + time + optional weekday
   chips; date-time picker (`crm-mobile-datetime`) with past-date warning and > 1 year error;
   plain-language summaries.

## Tests

`test_wait_timing.py`: calendar-day rule, past-time roll, weekday roll, run offset, `until`
future/past, DST gap and overlap, invalid zone → UTC, malformed settings rejected in both tiers,
missing values allowed in drafts only, past `until` allowed. `test_graph_validator.py`: modes
follow the tiers. `test_run_due_time.py`: the same "1 day at 10:00" Wait parks at 10:00 local in an
Asia/Kolkata org and an America/New_York org. Frontend: prettier, eslint, `ngc --noEmit`.
