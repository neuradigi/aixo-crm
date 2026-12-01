# Step 2 — One busy org can't hold up the others; runs can't live forever

## Goal

The 60 s sweep is the only thing that resumes waits, so it must be fair: an org with 10,000 runs
due at 10:00 can't make another org's single reminder wait hours. A run that is already on the
queue isn't queued again every minute. A run can't loop or live forever.

## Scope

1. Migration `0253_workflow_run_dispatched_at` (verify up / down / up):
   `tbl_workflow_runs.dispatched_at` (timestamptz, nullable) — when the run was last put on the
   queue for its current due time.
2. `data_access.py`:
   - `list_runs_due_for_resume(session, *, now, per_org=25, limit=500, lease_before=None)` — at
     most `per_org` due runs per org (`row_number() OVER (PARTITION BY org_id ORDER BY
     next_step_at)`), `limit` overall, oldest first; skips runs dispatched after `lease_before`.
   - `mark_dispatched(session, *, run_ids, now)` — one `UPDATE … WHERE id IN (…)`.
3. `engine.py`:
   - `resume_after_wait`: list with `per_org=25`, `limit=500`, lease 5 min → mark dispatched →
     commit → enqueue.
   - Every path that enqueues a run stamps `dispatched_at = now` (start, normal hop, interrupted
     re-run); every park on a wait clears it (so a 1-minute wait isn't held by the lease).
   - Limits checked before a step runs: 500 steps per run, 400 days since the run started → run
     errored with "Stopped: …" text (same style as the loop guard).

Not in this step: quiet-hours defer (Step 3); `end_reason` codes (Step 7).

## Tests

`test_run_due_time.py` (additions):
- org A with 30 due runs and org B with 1 → one sweep lists 25 of A's and B's;
- a run dispatched 1 min ago isn't listed; 6 min ago it is; `resume_after_wait` marks what it
  dispatches, so an immediate second sweep finds nothing;
- parking on a wait clears `dispatched_at`;
- a run at the step limit / past the lifetime limit is errored with the limit message, its step
  not executed.
