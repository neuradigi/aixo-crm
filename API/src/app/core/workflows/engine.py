"""Workflow execution engine.

Public entry points:

  * :func:`start_run` — invoked by the Step-5 trigger handlers. Inserts
    a run row in ``status='pending'``, due now, pointed at the trigger
    node + enqueues the first :func:`process_step` Celery dispatch.
  * :func:`process_step` — Celery task body. Claims the current step
    (compare-and-set ``pending → running`` on a due run, so a duplicate
    dispatch does nothing), resolves the node's action handler, runs it,
    persists a step_run audit row, then advances to the next node.
    Recursion happens via Celery enqueue, never inline — Celery's
    scheduler-latency budgets the per-hop tail-latency.
  * :func:`resume_after_wait` — beat-driven sweep. Pulls runs whose
    ``next_step_at <= now()`` and re-dispatches :func:`process_step` —
    parked waits resume, and a hop whose enqueue was lost is retried.
  * :func:`resume_run` — wakes a run parked on a wait-for-event node.
  * :func:`reap_interrupted_runs` — closes steps whose worker died.

Due time (workflow-sequences Step 1):

  Every ``pending`` run carries ``next_step_at`` — when it is due (a
  DB CHECK enforces it). Normal hops are due immediately; waits later.

Wait-node mechanics:

  When the engine advances TO a node whose type is in :data:`_WAIT_TYPES`,
  it sets ``run.next_step_at = now + delay_seconds`` (read from
  ``node.config.delay_seconds`` or, when absent, ``max_wait_seconds``)
  and leaves ``status='pending'``. The beat sweep picks the run up
  later; the next ``process_step`` execution treats the wait node as
  completed and walks past it. Wait-for-event nodes park themselves
  with an event-wait row; only :func:`resume_run` wakes those.

Trigger-node mechanics:

  Trigger nodes (type prefix ``trigger.``) resolve to the single
  registered ``trigger`` handler from :mod:`core.workflows.actions`.
  The handler is a no-op that just records the enrollment; the actual
  event-payload extraction happens during ``start_run``.

Goal-node terminal handling:

  When the executed node's id matches ``workflow.goal_node_id`` AND has
  no outbound edges, the run terminates with ``outcome='goal_reached'``.
  Otherwise no-outbound terminates with ``outcome='completed'``.

Error policy:

  Any exception from an action handler is caught, the traceback message
  written to ``step_run.error``, and the run set to ``status='errored'``
  with ``outcome='errored'``. Step 19 surfaces the failure on the
  run-history UI. Retry / DLQ policies are deferred per the Step-4
  spec; v1 errors are terminal.

Clock-skew note:

  Celery ``eta`` for waits has worker-clock skew implications — under
  heavy load a 60s wait could fire 60-90s late. Acceptable for the
  marketing-nurture use cases this engine targets; if sub-second
  precision is ever required, swap the Celery enqueue for a tight
  asyncio.sleep + same-worker continuation (much higher ops cost).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.workflows import data_access as _da
from src.app.core.workflows import local_time, stop_rules, wait_timing
from src.app.core.workflows.actions import (
    ActionNotRegistered,
    is_registered,
)
from src.app.core.workflows.actions import (
    resolve as resolve_action,
)
from src.app.core.workflows.constants import DELAY_WAIT_TYPES, EVENT_WAIT_TYPES
from src.app.core.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunOutcome,
    WorkflowRunStatus,
    WorkflowStatus,
    WorkflowStepRun,
    WorkflowStepRunStatus,
)

logger = logging.getLogger(__name__)


#: Loop guard (``tasks/workflow-builder-contract`` D6). A run started
#: while another run's step executes — by an event that step published,
#: or by "Enroll in workflow" — is one hop deeper than that run. A run
#: deeper than this is recorded as stopped instead of running.
MAX_CHAIN_DEPTH = 5
_LOOP_STOPPED = (
    f"Stopped: workflows started each other more than {MAX_CHAIN_DEPTH} times "
    "in a row (loop guard)."
)

#: Run limits (workflow-sequences Step 2): a run that takes this many
#: steps, or is still going this long after it started, is stopped —
#: the backstop for loops through wait-for-event timeout edges and for
#: runs held on a workflow that is never resumed.
MAX_STEPS_PER_RUN = 500
MAX_RUN_LIFETIME = timedelta(days=400)
_STEP_LIMIT_STOPPED = f"Stopped: the run took more than {MAX_STEPS_PER_RUN} steps (step limit)."
_LIFETIME_LIMIT_STOPPED = (
    f"Stopped: the run was still going {MAX_RUN_LIFETIME.days} days after it started "
    "(lifetime limit)."
)

#: Chain depth of the run whose step is executing, ``None`` outside a
#: step. The event bus delivers in-process, so a run started by an
#: event that step published reads its parent's depth here. Loops
#: through outside systems (webhook → external app → CRM API) start
#: again at 0.
_running_chain_depth: ContextVar[int | None] = ContextVar("workflow_chain_depth", default=None)


# Node-type prefixes the engine recognises for routing.
_TRIGGER_PREFIX = "trigger"
# Types parked on arrival by ``_advance`` (``next_step_at = now +
# delay``): delay waits, plus the legacy ``flow.wait_for_event``
# spelling, whose built-in handler is a pass-through. The canvas's
# ``flow_control.wait_for_event`` is handled differently — its action
# handler writes a row to ``tbl_workflow_event_waits`` + parks itself.
_WAIT_TYPES = DELAY_WAIT_TYPES | {"flow.wait_for_event"}
# Wait-for-event variants — the engine doesn't advance past them;
# ``resume_run`` does.
_WAIT_FOR_EVENT_TYPES = EVENT_WAIT_TYPES


# --- Action handler contract ---------------------------------------------


@dataclass(slots=True)
class ActionResult:
    """Returned by an action handler. The engine reads this to decide
    how to advance:

      * ``next_edge_label`` — when the node has multiple outbound edges
        (branch / switch / ab-split), the engine matches by edge
        ``label`` to pick the next node. ``None`` means "follow the
        single outbound edge", or terminate when there are zero.
      * ``output`` — variables to merge into ``run.state`` for
        downstream nodes' variable resolution.
      * ``skip_reason`` — when non-None, the step is recorded with
        ``status='skipped'`` + ``skip_reason=…`` instead of
        ``status='completed'``. Compliance gates (Step 12) use this to
        record DPDP / quiet-hours / frequency-cap rejections.
      * ``defer_until`` — "not now, try this step again then" (quiet
        hours). The engine records the attempt (``skip_reason``, e.g.
        ``deferred_quiet_hours``) and holds the run on the same step
        instead of advancing — the message is delayed, never dropped.
    """

    next_edge_label: str | None = None
    output: dict[str, Any] | None = None
    skip_reason: str | None = None
    defer_until: datetime | None = None


#: Async handler signature: ``handle(session, *, run, step_run, node,
#: context) -> ActionResult``. Steps 7-11 register concrete handlers.
ActionHandler = Callable[..., Awaitable[ActionResult]]


# --- Dry-run support (Step 14) ------------------------------------------


@dataclass(slots=True)
class DryRunStep:
    """One hop in a dry-run trace."""

    node_id: str
    node_type: str
    edge_label: str | None
    skip_reason: str | None


@dataclass(slots=True)
class DryRunResult:
    """Synthetic ``start_run`` result for ``dry_run=True``.

    No DB rows are written. ``steps`` records every node the engine
    would visit; ``outcome`` records what the run would finish with.
    """

    workflow_id: uuid.UUID
    steps: list[DryRunStep]
    outcome: str
    error: str | None


# Hard ceiling on dry-walk depth so a malformed graph (e.g. a cycle
# through a wait-for-event timeout edge) can't spin forever in the
# test-fire path.
_DRY_RUN_MAX_HOPS = 200


# --- start_run ----------------------------------------------------------


async def start_run(
    session: AsyncSession,
    *,
    workflow: Workflow,
    contact_id: uuid.UUID | None,
    trigger_event_id: str | None,
    trigger_payload: dict[str, Any] | None = None,
    dry_run: bool = False,
    entity: tuple[str, uuid.UUID] | None = None,
) -> WorkflowRun | DryRunResult:
    """Enrol a contact into a workflow. Inserts the run row pointed
    at the trigger node + enqueues the first :func:`process_step`
    Celery dispatch. ``entity`` is the lead / invoice the triggering
    event is about, already checked to exist in the workflow's org
    (``trigger_handlers``) — stop rules end only that record's runs.

    Raises :class:`ValueError` when the workflow's graph has no
    trigger node (the Step-2 validator should have caught this on
    publish; we double-check defensively)."""
    graph = workflow.graph or {}
    nodes = graph.get("nodes") or []
    trigger_node = next(
        (n for n in nodes if str(n.get("type", "")).startswith(_TRIGGER_PREFIX)),
        None,
    )
    if trigger_node is None:
        raise ValueError(f"workflow {workflow.id} has no trigger node — refusing to start")

    if dry_run:
        # Test-fire path: walk the graph in memory + return a synthetic
        # trace. No rows are written; no adapter calls run. The frontend
        # uses this to preview what a real fire would do.
        return _dry_walk(workflow=workflow, start_node_id=trigger_node["id"])

    parent_depth = _running_chain_depth.get()
    now = datetime.now(UTC)
    run = WorkflowRun(
        org_id=workflow.org_id,
        workflow_id=workflow.id,
        version=workflow.current_version,
        contact_id=contact_id,
        trigger_event_id=trigger_event_id,
        trigger_payload=trigger_payload or {},
        status=WorkflowRunStatus.pending,
        current_node_id=trigger_node["id"],
        next_step_at=now,
        dispatched_at=now,
        entity_type=entity[0] if entity else None,
        entity_id=entity[1] if entity else None,
        state={},
        chain_depth=0 if parent_depth is None else parent_depth + 1,
    )
    if run.chain_depth > MAX_CHAIN_DEPTH:
        # Recorded, so the stop shows in run history; never scheduled.
        run.status = WorkflowRunStatus.canceled
        run.outcome = WorkflowRunOutcome.canceled
        run.current_node_id = None
        run.next_step_at = None
        run.dispatched_at = None
        run.error = _LOOP_STOPPED
        run.completed_at = now
    _da.insert_run(session, run)
    await session.commit()
    await session.refresh(run)
    if run.status == WorkflowRunStatus.canceled:
        logger.warning(
            "workflows.engine.start_run loop_guard org=%s workflow=%s run=%s depth=%s",
            workflow.org_id,
            workflow.id,
            run.id,
            run.chain_depth,
        )
        return run

    _schedule_process_step(run.id)
    logger.info(
        "workflows.engine.start_run org=%s workflow=%s run=%s contact=%s trigger_node=%s",
        workflow.org_id,
        workflow.id,
        run.id,
        contact_id,
        trigger_node["id"],
    )
    return run


# --- process_step --------------------------------------------------------


async def process_step(run_id: uuid.UUID) -> dict[str, Any]:
    """Celery-task body. Claims the run's current step, runs the
    action handler, persists a step_run audit row, advances the run.
    Re-enqueues :func:`process_step` for the next hop unless the next
    node is a wait (parked) or the run terminates.

    The claim is a compare-and-set ``pending → running`` on a due run
    that isn't parked on an event wait, so a duplicate or early
    dispatch (a stale Celery retry, the sweep re-queuing a run that is
    already queued) does nothing.
    """
    from src.app.shared.context import RequestContext, reset_context, set_context
    from src.app.shared.db import async_session

    async with async_session() as session:
        run = await _da.claim_due_run(session, run_id=run_id, now=datetime.now(UTC))
        if run is None:
            await session.rollback()
            logger.info(
                "workflows.engine.process_step not_claimable run_id=%s",
                run_id,
            )
            return {"status": "not_claimable"}
        await session.commit()

        token = set_context(RequestContext(org_id=run.org_id, user_id=None))
        try:
            return await _execute_current_node(session, run)
        finally:
            reset_context(token)


async def _execute_current_node(session: AsyncSession, run: WorkflowRun) -> dict[str, Any]:
    """Hot path. Loads the workflow, picks the current node, runs
    the action handler, persists the step_run + run outcome, then
    either parks (wait) / terminates / advances."""
    workflow = await _da.get_workflow(session, org_id=run.org_id, workflow_id=run.workflow_id)
    if workflow is None:
        _mark_run_errored(run, error="workflow not found")
        await session.commit()
        return {"status": "errored", "reason": "workflow_missing"}

    # If the operator archived the workflow mid-run, terminate the
    # run as canceled rather than continuing under the old graph.
    if workflow.status == WorkflowStatus.archived:
        _end_run(
            run,
            status=WorkflowRunStatus.canceled,
            outcome=WorkflowRunOutcome.canceled,
            end_reason="archived",
        )
        await session.commit()
        return {"status": "canceled", "reason": "workflow_archived"}

    # Paused workflow: hold the run where it is (node + due time kept)
    # until it is resumed — nothing runs, nothing is lost.
    if workflow.status == WorkflowStatus.paused:
        run.status = WorkflowRunStatus.paused
        await session.commit()
        return {"status": "paused", "reason": "workflow_paused"}

    nodes_by_id = workflow.graph_nodes_by_id
    if run.current_node_id is None or run.current_node_id not in nodes_by_id:
        _mark_run_errored(
            run,
            error=f"current_node '{run.current_node_id}' not in graph",
        )
        await session.commit()
        return {"status": "errored", "reason": "node_missing"}

    node = nodes_by_id[run.current_node_id]

    # Allocate the next step_index + write the running step_run row.
    step_index = await _da.next_step_index(session, run_id=run.id)
    limit_error = _run_limit_error(run, step_index=step_index)
    if limit_error is not None:
        _mark_run_errored(run, error=limit_error)
        await session.commit()
        return {"status": "errored", "reason": "run_limit"}

    # Stop rules checked against the run's live lead / invoice before
    # every step — catches a close whose event was missed or raced the
    # enrolment.
    record = await _load_run_entity(session, run)
    stop = _entity_stop(run, workflow, record)
    if stop is not None:
        _end_run(run, status=stop[0], outcome=stop[1], end_reason=stop[2])
        await session.commit()
        return {"status": run.status.value, "reason": stop[2]}

    step_run = WorkflowStepRun(
        org_id=run.org_id,
        run_id=run.id,
        node_id=run.current_node_id,
        step_index=step_index,
        status=WorkflowStepRunStatus.running,
        payload=node.get("config") or {},
    )
    _da.insert_step_run(session, step_run)
    await session.commit()
    await session.refresh(step_run)

    # Resolve + execute the action handler. Runs it starts (events it
    # publishes, enrolments) inherit this run's chain depth + 1.
    try:
        handler = _resolve_handler_for_node(node)
        context = await _build_handler_context(session, run, record=record)
        depth_token = _running_chain_depth.set(run.chain_depth)
        try:
            result = await handler(
                session,
                run=run,
                step_run=step_run,
                node=node,
                context=context,
            )
        finally:
            _running_chain_depth.reset(depth_token)
    except ActionNotRegistered as exc:
        return await _finalize_step_error(session, run=run, step_run=step_run, error=str(exc))
    except Exception as exc:
        return await _finalize_step_error(session, run=run, step_run=step_run, error=str(exc))

    # A stop rule / archive may have ended the run while the step ran.
    # Lock the row and keep that ending (wait-for-event handlers park
    # the run themselves and are skipped).
    if node.get("type") not in _WAIT_FOR_EVENT_TYPES and await _ended_meanwhile(session, run):
        _record_step(step_run, result)
        await session.commit()
        return {"status": "ended", "reason": "ended_while_running"}

    # Quiet hours: hold the run on this step and try again later.
    if result.defer_until is not None:
        result = await _hold_on_step(session, run=run, step_run=step_run, result=result)
        if result is None:
            return {"status": run.status.value}

    # Persist step outcome.
    _record_step(step_run, result)

    # Merge handler output into run.state for downstream variable
    # resolution.
    if result.output:
        merged = dict(run.state or {})
        merged.update(result.output)
        run.state = merged

    # Step 11 — wait-for-event handlers self-park the run by
    # inserting a row in tbl_workflow_event_waits + setting
    # next_step_at. Don't advance past them; the matching event
    # publish OR the timeout beat sweep calls ``resume_run`` to
    # follow the appropriate edge.
    if node.get("type") in _WAIT_FOR_EVENT_TYPES:
        await session.commit()
        return {"status": run.status.value}

    await _advance(
        session,
        workflow=workflow,
        run=run,
        nodes_by_id=nodes_by_id,
        output_edge_label=result.next_edge_label,
    )
    return {"status": run.status.value}


async def _finalize_step_error(
    session: AsyncSession,
    *,
    run: WorkflowRun,
    step_run: WorkflowStepRun,
    error: str,
) -> dict[str, Any]:
    """Common error-path: write the failure to both rows + terminate
    the run — unless a stop rule / archive already ended it."""
    step_run.status = WorkflowStepRunStatus.errored
    step_run.error = error
    step_run.completed_at = datetime.now(UTC)
    if not await _ended_meanwhile(session, run):
        _mark_run_errored(run, error=error)
    await session.commit()
    logger.warning(
        "workflows.engine step_errored run=%s node=%s error=%s",
        run.id,
        run.current_node_id,
        error,
    )
    return {"status": "errored", "reason": error}


#: Quiet-hours hold (workflow-sequences Step 3). A hold must end at
#: least this far ahead — anything sooner means a misconfigured window
#: and would retry every sweep.
_MIN_HOLD = timedelta(seconds=60)
#: A step held this many times in a row is given up on.
MAX_CONSECUTIVE_HOLDS = 7
#: Held runs are released over this many minutes (per-run offset), so a
#: morning's backlog isn't one burst.
_HOLD_SPREAD_MINUTES = 15
_HELD_PREFIX = "deferred_"


async def _hold_on_step(
    session: AsyncSession,
    *,
    run: WorkflowRun,
    step_run: WorkflowStepRun,
    result: ActionResult,
) -> ActionResult | None:
    """Hold the run on its current step until ``result.defer_until``
    (plus a per-run 0-14 min offset); the sweep re-runs the step then.
    Commits and returns ``None`` when held. Returns a skip result
    instead — the run moves on — when the hold is too short to be real
    (``defer_invalid``) or the step was already held
    :data:`MAX_CONSECUTIVE_HOLDS` times in a row (``deferred_too_long``)."""
    now = datetime.now(UTC)
    defer_until = result.defer_until
    if defer_until is None or defer_until <= now + _MIN_HOLD:
        return ActionResult(output={"skip_reason": "defer_invalid"}, skip_reason="defer_invalid")

    recent = await _da.list_recent_steps(
        session,
        run_id=run.id,
        before_step_index=step_run.step_index,
        limit=MAX_CONSECUTIVE_HOLDS,
    )
    held_in_a_row = 0
    for node_id, skip_reason in recent:
        if node_id != step_run.node_id or not (skip_reason or "").startswith(_HELD_PREFIX):
            break
        held_in_a_row += 1
    if held_in_a_row >= MAX_CONSECUTIVE_HOLDS:
        return ActionResult(
            output={"skip_reason": "deferred_too_long"}, skip_reason="deferred_too_long"
        )

    step_run.status = WorkflowStepRunStatus.skipped
    step_run.skip_reason = result.skip_reason or f"{_HELD_PREFIX}until_later"
    step_run.completed_at = now
    run.status = WorkflowRunStatus.pending
    run.next_step_at = defer_until + timedelta(minutes=run.id.int % _HOLD_SPREAD_MINUTES)
    run.dispatched_at = None
    await session.commit()
    return None


def _run_limit_error(run: WorkflowRun, *, step_index: int) -> str | None:
    """The "Stopped: …" text when the run hit a run limit, else None."""
    if step_index >= MAX_STEPS_PER_RUN:
        return _STEP_LIMIT_STOPPED
    if run.started_at < datetime.now(UTC) - MAX_RUN_LIFETIME:
        return _LIFETIME_LIMIT_STOPPED
    return None


def _record_step(step_run: WorkflowStepRun, result: ActionResult) -> None:
    if result.skip_reason:
        step_run.status = WorkflowStepRunStatus.skipped
        step_run.skip_reason = result.skip_reason
    else:
        step_run.status = WorkflowStepRunStatus.completed
    step_run.output_edge_label = result.next_edge_label
    step_run.completed_at = datetime.now(UTC)


async def _ended_meanwhile(session: AsyncSession, run: WorkflowRun) -> bool:
    """Lock the run row; True when it is no longer ``running`` (a stop
    rule or archive ended it while its step executed). The lock is held
    until the caller commits, so an ending arriving now waits."""
    status = await _da.lock_run_status(session, run_id=run.id)
    return status != WorkflowRunStatus.running


def _end_run(
    run: WorkflowRun,
    *,
    status: WorkflowRunStatus,
    outcome: WorkflowRunOutcome,
    end_reason: str,
) -> None:
    run.status = status
    run.outcome = outcome
    run.end_reason = end_reason
    run.current_node_id = None
    run.next_step_at = None
    run.completed_at = datetime.now(UTC)


async def _load_run_entity(session: AsyncSession, run: WorkflowRun) -> Any | None:
    """The run's live lead / invoice (``None`` when it has none, or the
    record is gone / in another org)."""
    if run.entity_id is None:
        return None
    if run.entity_type == stop_rules.ENTITY_LEAD:
        from src.app.core.leads import data_access as leads_da

        record = await leads_da.get_lead_by_id(session, run.entity_id)
    elif run.entity_type == stop_rules.ENTITY_INVOICE:
        from src.app.core.billing import data_access as billing_da

        record = await billing_da.get_invoice_by_id(session, run.entity_id)
    else:
        return None
    return record if record is not None and record.org_id == run.org_id else None


def _status_value(record: Any) -> str:
    status = getattr(record, "status", None)
    return str(getattr(status, "value", status) or "")


def _entity_stop(
    run: WorkflowRun, workflow: Workflow, record: Any | None
) -> tuple[WorkflowRunStatus, WorkflowRunOutcome, str] | None:
    """``(status, outcome, end_reason)`` when the workflow's stop rules
    say this run should end given its record's live state, else None.
    Runs without a lead / invoice skip the check."""
    rules = set(workflow.stop_rules or [])
    goal = (WorkflowRunStatus.completed, WorkflowRunOutcome.goal_reached)
    stopped = (WorkflowRunStatus.canceled, WorkflowRunOutcome.canceled)
    prefix = stop_rules.STOP_REASON_PREFIX
    lead_rules = {"lead_won", "lead_lost", "lead_worked"}
    if run.entity_type == stop_rules.ENTITY_LEAD and rules & lead_rules:
        if record is None:
            return (*stopped, "lead_missing")
        status = _status_value(record)
        if status == "won" and "lead_won" in rules:
            return (*goal, f"{prefix}lead_won")
        if status == "lost" and "lead_lost" in rules:
            return (*stopped, f"{prefix}lead_lost")
        worked_at = getattr(record, "last_activity_at", None)
        if "lead_worked" in rules and worked_at is not None and worked_at > run.started_at:
            return (*stopped, f"{prefix}lead_worked")
    if run.entity_type == stop_rules.ENTITY_INVOICE and "invoice_paid" in rules:
        if record is None:
            return (*stopped, "invoice_missing")
        status = _status_value(record)
        if status == "paid":
            return (*goal, f"{prefix}invoice_paid")
        if status == "void":
            return (*stopped, "invoice_void")
    return None


def _mark_run_errored(run: WorkflowRun, *, error: str) -> None:
    run.status = WorkflowRunStatus.errored
    run.outcome = WorkflowRunOutcome.errored
    run.error = error
    run.completed_at = datetime.now(UTC)


def _resolve_handler_for_node(node: dict[str, Any]) -> ActionHandler:
    """Pick the action handler for a node.

    Trigger nodes (any ``trigger.*`` type) share the single registered
    ``trigger`` handler — operators don't register per-event triggers
    individually. Wait + flow nodes share the built-in pass-through
    handlers registered at module import. Everything else dispatches
    on the literal ``node['type']``.
    """
    node_type = str(node.get("type") or "")
    if node_type.startswith(_TRIGGER_PREFIX + ".") or node_type == _TRIGGER_PREFIX:
        return resolve_action("trigger")
    # Wait nodes get a built-in no-op pass-through; the engine
    # post-process step recognises the wait + parks the run.
    if node_type in _WAIT_TYPES and not is_registered(node_type):
        return resolve_action("flow.wait")
    return resolve_action(node_type)


async def _build_handler_context(
    session: AsyncSession, run: WorkflowRun, *, record: Any | None = None
) -> dict[str, Any]:
    """Context dict passed to every action handler. Steps 7-11 read
    ``contact`` / ``trigger_payload`` / ``run_state`` from here to
    render variables.

    Additionally spreads every dict-valued top-level key of
    ``trigger_payload`` into the top level of the context so template
    bodies can use short forms like ``{{ task.title }}`` or
    ``{{ assignee.email }}`` instead of the long
    ``{{ trigger_payload.task.title }}`` form. The spread is additive
    (never overwrites ``contact`` / ``trigger_payload`` / ``run_state``)
    and only shallow, so callers relying on the original
    ``trigger_payload.*`` path still work.

    ``record`` is the run's live lead / invoice: its current status
    (and, for a lead, stage, owner, source, score, budget and custom
    fields) overlay the enrolment-time snapshot, so an If/else on
    ``lead.status`` sees a later close. The contact is always read live.
    """
    contact_dict: dict[str, Any] | None = None
    if run.contact_id is not None:
        from sqlalchemy import select as _select

        from src.app.core.contacts.models import Contact

        contact = (
            await session.execute(_select(Contact).where(Contact.id == run.contact_id))
        ).scalar_one_or_none()
        if contact is not None:
            # Contact stores only ``full_name``; split it so templates
            # using ``{{contact.first_name}}`` / ``{{contact.last_name}}``
            # resolve. Mirrors ``diagnostics.synthesise_payload_for_event``.
            _name_parts = (contact.full_name or "").split(" ", 1)
            contact_dict = {
                "id": str(contact.id),
                "full_name": contact.full_name,
                "first_name": _name_parts[0] or None,
                "last_name": _name_parts[1] if len(_name_parts) > 1 else None,
                "email": contact.email,
                "phone": contact.phone,
                "custom_data": contact.custom_data or {},
            }
    trigger_payload = run.trigger_payload or {}
    context: dict[str, Any] = {
        "contact": contact_dict,
        "trigger_payload": trigger_payload,
        "run_state": run.state or {},
    }
    _RESERVED_TOP_KEYS = {"contact", "trigger_payload", "run_state"}
    for k, v in trigger_payload.items():
        if k in _RESERVED_TOP_KEYS:
            continue
        if isinstance(v, dict) and k not in context:
            context[k] = v
    if record is not None and run.entity_type in (
        stop_rules.ENTITY_LEAD,
        stop_rules.ENTITY_INVOICE,
    ):
        live: dict[str, Any] = {"id": str(record.id), "status": _status_value(record)}
        if run.entity_type == stop_rules.ENTITY_LEAD:
            live["pipeline_stage"] = getattr(record, "pipeline_stage", None)
            owner = getattr(record, "assigned_to_id", None)
            live["assigned_to_id"] = str(owner) if owner else None
            source = getattr(record, "source", None)
            live["source"] = getattr(source, "value", source)
            live["score"] = getattr(record, "lead_score", None)
            budget = getattr(record, "budget", None)
            live["budget"] = float(budget) if budget is not None else None
            live["custom_data"] = getattr(record, "custom_data", None) or {}
        snapshot = context.get(run.entity_type)
        context[run.entity_type] = {**(snapshot if isinstance(snapshot, dict) else {}), **live}
    return context


# --- _advance -----------------------------------------------------------


async def _advance(
    session: AsyncSession,
    *,
    workflow: Workflow,
    run: WorkflowRun,
    nodes_by_id: dict[str, dict[str, Any]],
    output_edge_label: str | None,
) -> None:
    """Pick the next node + persist the transition.

    Routing rules:

      * If the executed node has an ``output_edge_label`` (branch /
        switch / ab_split), pick the outbound edge whose ``label``
        matches. No matching edge → terminate (treats unmatched
        branches as run-end).
      * Else if there's exactly one outbound edge, follow it
        (sequential path).
      * Else if there are multiple unlabeled outbound edges, follow
        the first deterministically (operator's edge insertion order
        becomes the de facto priority).
      * Else (no outbound edges) → terminate. Set outcome to
        ``goal_reached`` when the executed node IS the workflow's
        goal node, otherwise ``completed``.

    Wait-node parking: when the chosen NEXT node is a wait, set
    ``run.next_step_at = now + delay_seconds`` and leave
    ``status='pending'`` so the beat sweep picks it up later. No
    Celery enqueue from here for the wait path. A normal hop is due
    immediately (``next_step_at = now``) and enqueued.
    """
    edges = (workflow.graph or {}).get("edges") or []
    outbound = [e for e in edges if e.get("source") == run.current_node_id]

    next_node_id: str | None = None
    if output_edge_label is not None:
        matching = [e for e in outbound if e.get("label") == output_edge_label]
        if matching:
            next_node_id = matching[0].get("target")
    elif outbound:
        next_node_id = outbound[0].get("target")

    if next_node_id is None or next_node_id not in nodes_by_id:
        # Terminal — workflow ends here.
        is_goal = workflow.goal_node_id is not None and workflow.goal_node_id == run.current_node_id
        run.status = WorkflowRunStatus.completed
        run.outcome = WorkflowRunOutcome.goal_reached if is_goal else WorkflowRunOutcome.completed
        run.completed_at = datetime.now(UTC)
        run.current_node_id = None
        run.next_step_at = None
        await session.commit()
        return

    next_node = nodes_by_id[next_node_id]
    next_type = str(next_node.get("type") or "")

    # Park on wait nodes — the beat sweep will resume. Not queued, so
    # no dispatch lease.
    if next_type in _WAIT_TYPES:
        run.current_node_id = next_node_id
        try:
            resume_at = await _wait_resume_at(session, run=run, node=next_node)
        except wait_timing.InvalidWaitConfig as exc:
            _mark_run_errored(run, error=f"Stopped: this Wait step {exc}.")
            await session.commit()
            return
        run.next_step_at = resume_at
        run.dispatched_at = None
        run.status = WorkflowRunStatus.pending
        await session.commit()
        return

    # Normal hop — advance + re-enqueue the next step via Celery. Due
    # now; the sweep re-dispatches it if this enqueue is lost (after
    # the dispatch lease).
    now = datetime.now(UTC)
    run.current_node_id = next_node_id
    run.next_step_at = now
    run.dispatched_at = now
    run.status = WorkflowRunStatus.pending
    await session.commit()
    _schedule_process_step(run.id)


async def _wait_resume_at(
    session: AsyncSession, *, run: WorkflowRun, node: dict[str, Any]
) -> datetime:
    """When a run arriving at this Wait continues. ``duration`` waits
    count seconds; ``days_at_time`` / ``until`` read the org's timezone
    (one lookup, only for those modes). Raises
    :class:`wait_timing.InvalidWaitConfig` for unusable settings."""
    cfg = node.get("config") or {}
    now = datetime.now(UTC)
    if wait_timing.mode_of(cfg) == wait_timing.MODE_DURATION:
        return now + timedelta(seconds=_extract_wait_seconds(node))

    from src.app.core.tenants import data_access as tenants_da

    org = await tenants_da.get_organization_by_id(session, run.org_id)
    return wait_timing.resume_at(
        cfg,
        now=now,
        tz=local_time.zone(org.timezone if org is not None else None),
        spread_minutes=run.id.int % wait_timing.SPREAD_MINUTES,
    )


def _extract_wait_seconds(node: dict[str, Any]) -> int:
    """Read the wait duration from a wait node's config. Honours
    ``delay_seconds`` first, then ``max_wait_seconds`` (the latter is
    used by ``flow.wait_for_event`` where the wait is bounded by an
    event but capped). Defaults to 60s if both are absent — the
    validator should have rejected those, but the engine defends."""
    cfg = node.get("config") or {}
    for key in ("delay_seconds", "max_wait_seconds"):
        value = cfg.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    return 60


# --- _dry_walk (Step 14 — test-fire support) -----------------------------


def _dry_walk(
    *,
    workflow: Workflow,
    start_node_id: str,
) -> DryRunResult:
    """Simulate a run synchronously without any DB writes or side effects.

    Walks the graph from ``start_node_id`` (the trigger), picking the
    first outbound edge at each fork — branch / switch / ab_split / wait-
    for-event all collapse to the first available label since there's
    no real event payload to evaluate against. Wait nodes are recorded
    as visited and walked past immediately (no actual delay).

    Bounded by ``_DRY_RUN_MAX_HOPS`` so a cyclic graph can't run forever.
    """
    graph = workflow.graph or {}
    nodes_by_id: dict[str, dict[str, Any]] = {
        n["id"]: n for n in (graph.get("nodes") or []) if "id" in n
    }
    edges = graph.get("edges") or []

    steps: list[DryRunStep] = []
    visited: set[str] = set()
    current: str | None = start_node_id

    for _ in range(_DRY_RUN_MAX_HOPS):
        if current is None or current not in nodes_by_id:
            outcome = (
                "goal_reached"
                if (
                    workflow.goal_node_id is not None
                    and steps
                    and steps[-1].node_id == workflow.goal_node_id
                )
                else "completed"
            )
            return DryRunResult(
                workflow_id=workflow.id,
                steps=steps,
                outcome=outcome,
                error=None,
            )

        if current in visited:
            # Cycle guard — record the loop and stop with an error.
            steps.append(
                DryRunStep(
                    node_id=current,
                    node_type=str(nodes_by_id[current].get("type") or ""),
                    edge_label=None,
                    skip_reason="dry_run_cycle_detected",
                )
            )
            return DryRunResult(
                workflow_id=workflow.id,
                steps=steps,
                outcome="errored",
                error="dry-run encountered a cycle",
            )
        visited.add(current)

        node = nodes_by_id[current]
        node_type = str(node.get("type") or "")

        # Pick the first outbound edge regardless of label — dry-run
        # can't evaluate real conditions, so we trace the deterministic
        # "happy path" through the graph.
        outbound = [e for e in edges if e.get("source") == current]
        next_edge_label = outbound[0].get("label") if outbound else None
        next_node_id = outbound[0].get("target") if outbound else None

        steps.append(
            DryRunStep(
                node_id=current,
                node_type=node_type,
                edge_label=next_edge_label,
                skip_reason=None,
            )
        )

        if next_node_id is None:
            is_goal = workflow.goal_node_id is not None and workflow.goal_node_id == current
            return DryRunResult(
                workflow_id=workflow.id,
                steps=steps,
                outcome="goal_reached" if is_goal else "completed",
                error=None,
            )
        current = next_node_id

    # Hop ceiling hit — surface as an error so a runaway graph is loud.
    return DryRunResult(
        workflow_id=workflow.id,
        steps=steps,
        outcome="errored",
        error=f"dry-run exceeded {_DRY_RUN_MAX_HOPS} hops",
    )


# --- resume_after_wait --------------------------------------------------

#: Per-tick sweep budget: no org gets more than ``SWEEP_PER_ORG`` of
#: the ``SWEEP_LIMIT`` runs dispatched each minute.
SWEEP_PER_ORG = 25
SWEEP_LIMIT = 500
#: A run the sweep (or a hop) queued isn't queued again for this long.
DISPATCH_LEASE = timedelta(minutes=5)


async def resume_after_wait(now: datetime | None = None) -> dict[str, int]:
    """Beat-driven sweep. Pulls pending runs whose ``next_step_at <=
    now()`` and re-dispatches :func:`process_step` for each. The
    Celery task body in :mod:`core.workflows.tasks` calls this on the
    60s cadence wired in ``celery_config.beat_schedule``.

    Cross-tenant — opens a session WITHOUT setting
    ``RequestContext.org_id`` so the partial index sweep returns
    every tenant's due runs in one pass. Fair: at most
    :data:`SWEEP_PER_ORG` runs per org per tick. Runs it dispatches
    are stamped first, so the next ticks skip them for
    :data:`DISPATCH_LEASE` while they sit on the queue.
    """
    from src.app.shared.db import async_session

    now = now or datetime.now(UTC)
    dispatched = 0

    async with async_session() as session:
        # Runs held by a pause whose workflow is active again (a resume
        # racing the hold) go back to waiting first.
        await _da.release_held_runs(session, now=now)
        rows = await _da.list_runs_due_for_resume(
            session,
            now=now,
            per_org=SWEEP_PER_ORG,
            limit=SWEEP_LIMIT,
            lease_before=now - DISPATCH_LEASE,
        )
        await _da.mark_dispatched(session, run_ids=[r.id for r in rows], now=now)
        await session.commit()
        for run in rows:
            _schedule_process_step(run.id)
            dispatched += 1

    logger.info(
        "workflows.engine.resume_after_wait found=%d dispatched=%d",
        len(rows),
        dispatched,
    )
    return {"found": len(rows), "dispatched": dispatched}


# --- reap_interrupted_runs ----------------------------------------------

#: A run still ``running`` this long after its step was claimed lost
#: its worker mid-step (crash, deploy restart).
INTERRUPTED_AFTER = timedelta(minutes=15)

#: Steps with no effect outside the run — safe to execute again after
#: an interruption. Any other step (send, record change, webhook, …)
#: may already have taken effect, so it is never repeated: at most one
#: message per step, and the rest of the sequence still runs.
_RERUNNABLE_TYPES = (
    DELAY_WAIT_TYPES
    | EVENT_WAIT_TYPES
    | {"flow.end", "flow_control.goal", "flow_control.ab_split", "branch.if", "branch.switch"}
)


async def reap_interrupted_runs(now: datetime | None = None, *, limit: int = 100) -> dict[str, int]:
    """Beat-driven (inside the 60 s sweep). For each run stuck in
    ``running`` past :data:`INTERRUPTED_AFTER`: close its open step
    row as errored ``interrupted``, then either re-run the step (flow
    steps) or move the run past it (steps with outside effects).

    Cross-tenant listing; each run is then re-locked and handled in
    its own session under its org's context."""
    from src.app.shared.context import RequestContext, reset_context, set_context
    from src.app.shared.db import async_session

    now = now or datetime.now(UTC)
    claimed_before = now - INTERRUPTED_AFTER
    counts = {"rerun": 0, "moved_on": 0, "errored": 0}

    async with async_session() as session:
        run_ids = await _da.list_stuck_running_runs(
            session, claimed_before=claimed_before, limit=limit
        )

    for run_id in run_ids:
        async with async_session() as session:
            run = await _da.lock_run_for_reap(session, run_id=run_id, claimed_before=claimed_before)
            if run is None:
                await session.rollback()
                continue
            token = set_context(RequestContext(org_id=run.org_id, user_id=None))
            try:
                result = await _recover_interrupted_run(session, run, now=now)
            finally:
                reset_context(token)
            counts[result] += 1
            logger.warning(
                "workflows.engine.interrupted run=%s org=%s node=%s result=%s",
                run.id,
                run.org_id,
                run.current_node_id,
                result,
            )

    return counts


async def _recover_interrupted_run(
    session: AsyncSession, run: WorkflowRun, *, now: datetime
) -> str:
    """Close the interrupted step and continue the run. Returns
    ``rerun`` / ``moved_on`` / ``errored``. Commits."""
    await _da.mark_open_steps_interrupted(session, run_id=run.id, now=now)

    workflow = await _da.get_workflow(session, org_id=run.org_id, workflow_id=run.workflow_id)
    nodes_by_id = workflow.graph_nodes_by_id if workflow is not None else {}
    node = nodes_by_id.get(run.current_node_id or "")
    if workflow is None or node is None:
        _mark_run_errored(run, error="interrupted")
        await session.commit()
        return "errored"

    node_type = str(node.get("type") or "")
    if node_type in _RERUNNABLE_TYPES or node_type.startswith(_TRIGGER_PREFIX):
        run.status = WorkflowRunStatus.pending
        run.next_step_at = now
        run.dispatched_at = now
        await session.commit()
        _schedule_process_step(run.id)
        return "rerun"

    await _advance(
        session,
        workflow=workflow,
        run=run,
        nodes_by_id=nodes_by_id,
        output_edge_label=None,
    )
    return "moved_on"


# --- Celery enqueue helpers ---------------------------------------------


def _schedule_process_step(run_id: uuid.UUID) -> None:
    """Fire-and-forget Celery enqueue. Imported lazily so the engine
    can be unit-tested without Celery; the import goes through the
    shim in :mod:`core.workflows.tasks` so dev shells without
    Celery installed don't break."""
    from src.app.core.workflows import tasks as _tasks

    try:
        _tasks.process_step.apply_async(args=(str(run_id),), countdown=0)
    except Exception:
        logger.exception(
            "workflows.engine.schedule_process_step failed run_id=%s",
            run_id,
        )


# --- resume_run (Step 11 — wait-for-event resume entrypoint) -------------


async def resume_run(
    run_id: uuid.UUID,
    *,
    output_edge_label: str,
    wait_id: uuid.UUID,
    node_id: str,
) -> dict[str, Any]:
    """Wake a run parked on wait-for-event node ``node_id`` and follow
    ``output_edge_label``. Called by the trigger handler when a
    matching event arrives (``event_received``) and by the
    ``expire_waits`` beat task when the wait lapses (``timeout``).

    Mechanics:

      1. Claims the run (compare-and-set ``pending → running`` while it
         is still on ``node_id``) and deletes the wait row in the same
         transaction — so the sweep can never see the run due without
         its wait row, and of two simultaneous resumes only one runs.
         A lost claim still deletes the (stale) wait row.
      2. Loads the workflow + current node.
      3. Writes a step_run row marking the wait as completed with
         ``output_edge_label`` set so the timeline shows whether
         this resume came from the matching event or the timeout.
      4. Calls ``_advance`` to follow the chosen edge.

    Returns ``{"status": "<run_status>"}`` — the same shape as
    ``process_step`` so the caller can log a uniform line.
    """
    from src.app.shared.context import (
        RequestContext,
        reset_context,
        set_context,
    )
    from src.app.shared.db import async_session

    async with async_session() as session:
        run = await _da.claim_parked_run(
            session, run_id=run_id, node_id=node_id, now=datetime.now(UTC)
        )
        await _da.delete_event_wait_by_id(session, wait_id=wait_id)
        await session.commit()
        if run is None:
            logger.info(
                "workflows.engine.resume_run not_claimable run_id=%s wait=%s",
                run_id,
                wait_id,
            )
            return {"status": "not_claimable"}

        token = set_context(RequestContext(org_id=run.org_id, user_id=None))
        try:
            workflow = await _da.get_workflow(
                session, org_id=run.org_id, workflow_id=run.workflow_id
            )
            if workflow is None:
                _mark_run_errored(run, error="workflow not found")
                await session.commit()
                return {"status": "errored", "reason": "workflow_missing"}

            nodes_by_id = workflow.graph_nodes_by_id
            current_id = run.current_node_id
            if current_id is None or current_id not in nodes_by_id:
                _mark_run_errored(
                    run,
                    error=f"current_node '{current_id}' not in graph",
                )
                await session.commit()
                return {"status": "errored", "reason": "node_missing"}

            # Validate the edge label exists out of the wait node.
            edges = (workflow.graph or {}).get("edges") or []
            outbound_labels = {
                e.get("label") for e in edges if e.get("source") == current_id and e.get("label")
            }
            if output_edge_label not in outbound_labels:
                _mark_run_errored(
                    run,
                    error=(
                        f"resume edge '{output_edge_label}' not found out of "
                        f"wait node '{current_id}'"
                    ),
                )
                await session.commit()
                return {"status": "errored", "reason": "edge_missing"}

            # Persist the resume step_run so the timeline shows the
            # wait completed + which path it took.
            step_index = await _da.next_step_index(session, run_id=run.id)
            wait_node = nodes_by_id[current_id]
            step_run = WorkflowStepRun(
                org_id=run.org_id,
                run_id=run.id,
                node_id=current_id,
                step_index=step_index,
                status=WorkflowStepRunStatus.completed,
                payload=wait_node.get("config") or {},
                output_edge_label=output_edge_label,
                completed_at=datetime.now(UTC),
            )
            _da.insert_step_run(session, step_run)
            if await _ended_meanwhile(session, run):
                await session.commit()
                return {"status": "ended", "reason": "ended_while_running"}
            await session.commit()
            await session.refresh(run)

            await _advance(
                session,
                workflow=workflow,
                run=run,
                nodes_by_id=nodes_by_id,
                output_edge_label=output_edge_label,
            )
            return {"status": run.status.value}
        finally:
            reset_context(token)


__all__ = [
    "INTERRUPTED_AFTER",
    "ActionHandler",
    "ActionResult",
    "process_step",
    "reap_interrupted_runs",
    "resume_after_wait",
    "resume_run",
    "start_run",
]
