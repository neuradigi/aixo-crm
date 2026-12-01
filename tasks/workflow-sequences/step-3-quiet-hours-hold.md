# Step 3 — Quiet hours hold the message; the template decides marketing vs transactional

## Goal

A message due during quiet hours goes out when they end instead of being silently skipped. Whether
a send is "marketing" (opt-out, quiet hours, frequency caps apply) comes from its **template**, so an
editor can't flip a workflow setting to push a promo past those checks — and appointment reminders
(transactional templates) still go out at night.

## Scope

1. `engine.py`:
   - `ActionResult.defer_until`.
   - `_hold_on_step`: the attempt is recorded (`skip_reason`, e.g. `deferred_quiet_hours`), the run
     stays on the same step (`pending`, `next_step_at = defer_until` + a per-run 0-14 min offset,
     `dispatched_at` cleared) and is not advanced; the sweep runs the step again — whole gate
     included — at that time.
   - Guards: a hold ending < 60 s ahead → skipped `defer_invalid`, run moves on; a step already
     held 7 times in a row → skipped `deferred_too_long`, run moves on.
2. `data_access.py`: `list_recent_steps` (the run's previous steps, newest first).
3. `actions/send.py`:
   - Every send loads its template **before** the compliance gate.
   - `_effective_category(template, node)`: `transactional` / `service` templates keep their
     category, everything else is `marketing`; a node `category` may only tighten to `marketing`.
     The unsubscribe footer uses the same category.
   - `_gate_or_skip` returns `defer_until` instead of mutating and committing the run.
4. `compliance.py`: `Defer` docstring.

## Tests

Skipped at the owner's request (2026-12-01, "no test"). Named for later: marketing send at 23:00
IST held to 09:00-09:14 then sent · transactional template sends at 23:00 · `is_marketing=false` with
a marketing template still opt-out gated · node override tightens, never loosens · start = end
window → `defer_invalid` · 8th hold → `deferred_too_long`.
