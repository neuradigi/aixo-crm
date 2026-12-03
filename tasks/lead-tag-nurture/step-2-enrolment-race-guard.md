# Step 2: Enrolment race guard

**Goal:** two events arriving at the same moment can no longer enrol the same lead (or contact)
into the same workflow twice.

Track: [README](README.md) · Layer: backend · Migration: none

## Changes

1. Add a DAL function in `workflows/data_access.py`:
   `lock_enrolment(session, *, workflow_id, key: str) -> None`. It runs
   `SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))` with
   `k = f"wf-enrol:{workflow_id}:{key}"`.
2. In [`trigger_handlers._maybe_start_run`](../../API/src/app/core/workflows/trigger_handlers.py#L201),
   call it **before** `find_existing_run`.
   - `key` is `lead:<id>` / `invoice:<id>` when the run has an entity, else `contact:<id>`.
   - Skip the lock when there is no contact and no entity (nothing to dedupe on).
3. The lock only works if it is held through the run insert and released by the same commit.
   - Read `engine.start_run` and confirm that the check, the insert and the commit share one
     transaction.
   - If `start_run` commits in a separate transaction, move the commit so the lock covers both.
     Keep the commit in a service-layer file.
4. The event-replay dedupe (`trigger_event_id`) is unchanged.

## Tests (`API/tests/workflows/`)

- Two `_maybe_start_run` calls for the same lead on a `once` workflow, run concurrently with
  `asyncio.gather` on two sessions, create exactly one run.
- Different leads on the same workflow are not blocked (both runs are created).
