# Step 1 — Waiting runs survive; one worker per step

## Goal

A run can wait for days and then carry on. Today the orphan reaper errors every `pending` run older
than 1 hour, so any wait longer than about an hour kills the sequence. After this step a run is only
ever ended for something that actually went wrong, and a step is executed by exactly one worker.

## Scope

1. Migration `0252_workflow_run_due_time` (verify up / down / up):
   - `tbl_workflow_runs.claimed_at` (timestamptz, nullable).
   - Backfill `next_step_at = now()` on `pending` rows where it is NULL.
   - `CHECK (status <> 'pending' OR next_step_at IS NOT NULL)` — a pending run always says when it is due.
   - Partial index on `claimed_at WHERE status = 'running'` (interrupted-run reaper);
     index on `tbl_workflow_event_waits.run_id` (the sweep's "no event wait" test).
2. `models.py`: the two columns / constraint / indexes mirrored.
3. `engine.py`:
   - `start_run` and normal hops set `next_step_at = now` (was NULL).
   - `process_step` claims through `data_access.claim_due_run` (compare-and-set `pending → running`
     where due and holding no event-wait row; stamps `claimed_at`) instead of lock-then-flip.
   - `resume_run(run_id, *, output_edge_label, wait_id)` claims through
     `data_access.claim_parked_run` (`pending → running` where `current_node_id` is the wait's node)
     and deletes the wait row in the same transaction. A failed claim still deletes the stale row.
   - `reap_interrupted_runs`: runs `running` with `claimed_at` (or, for rows from before this step,
     `started_at`) older than 15 min. The open step row is marked errored `interrupted`. Flow steps
     (trigger, wait, wait-for-event, branch, switch, split, goal, end) are re-run; any other step is
     not repeated — the run moves past it.
   - Wait type names stay as they are; sharing one set with the validator is Step 4 (changing the
     engine's set alone would alter how a legacy `flow.wait_for_event` behaves).
4. `data_access.py`: `claim_due_run`, `claim_parked_run`, `list_stuck_running_runs`,
   `lock_run_for_reap`, `mark_open_steps_interrupted`, `delete_event_wait_by_id`;
   `list_runs_due_for_resume` skips runs holding an event-wait row. Removed:
   `get_run_for_processing`, `select_orphaned_pending_runs`, `delete_event_wait`.
5. `service.py`: `reap_orphaned_pending_runs` removed.
6. `tasks.py`: the 60 s sweep calls `engine.reap_interrupted_runs`; `expire_waits` passes the wait to
   `resume_run` instead of deleting it first. `trigger_handlers._resume_matching_waits` the same.

Not in this step: per-org sweep share, dispatch lease, run limits (Step 2); quiet-hours defer
(Step 3); compare-and-set on writes *after* a node runs (Step 8).

## Tests

`test_run_due_time.py`:
- a run parked on a 3-day wait (started 3 days ago) is not reaped and is listed by the sweep once due;
- claiming twice executes once — the second claim returns nothing;
- a claim before `next_step_at` returns nothing;
- a run holding an event-wait row is neither listed by the sweep nor claimable; `resume_run` claims
  it, deletes the wait row, and a second resume for the same wait no-ops;
- `running` for 20 min on a send step → step errored `interrupted`, run moved to the next node, send
  not repeated; on a branch step → run back to `pending` at the same node;
- inserting a `pending` run without `next_step_at` violates the CHECK;
- `start_run` sets `next_step_at`.

Existing tests updated: orphan-reaper tests removed (`test_schedule_lifecycle_cascade.py`,
`test_workflow_schedules_dal.py`); `get_run_for_processing` test → `claim_due_run`; test fixtures that
insert `pending` runs give them a due time.

## Report extra

SQL to list runs already killed by the old reaper (`error = 'orphaned_pending'`), per org and
workflow — not revived automatically.
