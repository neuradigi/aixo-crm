# Step 5 — Loops can't run away

## Goal

Workflows that start each other can't loop forever: a chain of runs stops after 5 hops (and the
stop shows in run history), "Enroll in workflow" links that close a circle among active
workflows can't go live, and a step can't enroll a contact into its own workflow.

## Scope

1. `tbl_workflow_runs.chain_depth` (migration `0251_workflow_run_chain_depth`, default 0,
   verified up / down / up). Server-set only.
2. `engine.py`: while a step's handler runs, a context variable holds that run's depth. The
   event bus delivers in-process, so every run started during the step — by an event the step
   published (tag added, lead updated, …) or by "Enroll in workflow" — gets depth + 1 in
   `start_run`. Past `MAX_CHAIN_DEPTH = 5` the run is inserted as `canceled` with the error
   "Stopped: workflows started each other more than 5 times in a row (loop guard)." and never
   scheduled. Runs started by people, schedules or outside events start at 0 (recorded limit:
   loops through outside systems restart at 0).
3. `graph_service.py`: the live tier, given the workflow being saved, refuses "Enroll in
   workflow" links that close a circle among the org's **active** workflows (an inactive target
   breaks the chain — it can't be enrolled into), naming the loop: "… in a loop: this workflow
   -> 'Nurture' -> this workflow"; self-enrolment gets its own message. Runs under a per-org
   advisory lock (`data_access.lock_org_enroll_links`) held until the save commits, so two
   saves can't each add half a loop. Wired into update (active), activate and rollback (active).
4. A/B pairing used to flip both drafts to active with **no** go-live checks; it now goes
   through `_transition_status_in_session` (live tier, step permissions, loop check) with the
   caller's role.
5. `lifecycle.enroll_in_workflow` skips `self_enroll` at run time.

## Tests

`test_loop_guard.py` (depth 0 outside a step; +1 inside; past the limit recorded as stopped and
not scheduled; the handler sees its run's depth and the variable is cleared after; activating
the workflow that closes a loop refused with the loop named; self-enroll refused; a chain
without a loop goes live; self-enroll skipped at run time) · `test_ab_testing.py` (fixtures now
use the smallest graph that can go live).

`test_engine.py` (8) and `test_trigger_handlers.py` (5) fail the same with the pre-step
`engine.py`: they read runs through the app's own session factory, not the test database —
not caused by this step.
