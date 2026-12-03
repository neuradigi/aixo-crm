"""Bus → engine bridge for the workflows module.

Registers one universal handler (:func:`_on_event`) as a wildcard
subscriber via :func:`core.events.bus.subscribe_all`. On every
published event — whether a built-in catalog string or an org's
``custom.<key>`` fire from ``POST /custom-events/{id}/fire`` — the
handler walks the org's ``active`` workflows whose
``enabled_event_types`` includes the event type, evaluates the
re-enrollment rule, and calls :func:`core.workflows.engine.start_run`
for each match.

Subscriber registration happens at module import time via
:func:`register_subscribers` — see :mod:`core.workflows.__init__`
for the side-effect import.

Wildcard dispatch keeps custom events working without a
per-event subscription bootstrap: the org creates ``custom.foo`` at
runtime and the very next fire routes into this handler without any
subscriber-registry mutation. The matcher's array filter on
``enabled_event_types`` then narrows from "every active workflow"
to "every active workflow that listens on this event" in one
indexed SQL hit per published event.

Re-enrollment rules:

  * ``once``: refuse start_run when any prior non-canceled run
    exists for ``(workflow_id, contact_id)``. Captures the
    "enroll the contact at most once, ever" semantics.
  * ``daily``: refuse when a prior non-canceled run started on or
    after today's UTC midnight for ``(workflow_id, contact_id)``.
  * ``never``: always allow.

Idempotency:

  When the envelope carries ``event_id``, the handler checks for a
  prior run with the same ``(workflow_id, trigger_event_id)`` pair
  BEFORE the re-enrollment check. Replays of the same event get
  refused regardless of re-enrollment rule.

A/B sibling split:

  When the matched workflow has ``ab_sibling_id`` set,
  :func:`_split_for_ab` would 50/50-split the enrolment between
  the two siblings. v1 (Step 5) returns the workflow unchanged;
  Step 18 wires the actual split.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.events import bus as events_bus
from src.app.core.events.conditions import evaluate_safe
from src.app.core.events.event_catalog import LEAD_TAGGED, LEAD_UNTAGGED
from src.app.core.workflows import data_access as _da
from src.app.core.workflows import stop_rules
from src.app.core.workflows.models import (
    Workflow,
    WorkflowReEnrollmentRule,
)

logger = logging.getLogger(__name__)

#: ``end_reason`` of a "Lead tagged" run whose tag was removed. Not a stop
#: rule (no ``stop:`` prefix), so the run doesn't count as enrolled and
#: adding the tag back starts the nurture again.
TAG_REMOVED_REASON = "tag_removed"


async def _on_event(envelope: dict[str, Any]) -> None:
    """Universal handler — fans every published event into the
    workflow matcher + engine.

    The envelope carries:
      * ``event_type``  — the published event-type string.
      * ``org_id``      — tenant scope. Required.
      * ``event_id``    — publisher-supplied idempotency key.
      * ``contact_id``  — optional. When set, runs enrol the named
                          contact; when absent, runs enrol with
                          ``contact_id=NULL`` (e.g. ``time.daily_tick``).

    Failure mode: any exception inside this handler is logged but
    NOT re-raised — the bus already swallows handler exceptions to
    isolate one bad subscriber from the rest, but we log per-handler
    so the operator can investigate via the run-history UI."""
    from src.app.shared.context import (
        RequestContext,
        reset_context,
        set_context,
    )
    from src.app.shared.db import async_session

    event_type = envelope.get("event_type")
    org_id = envelope.get("org_id")
    if not event_type or org_id is None:
        # Defensive — the bus envelope guarantees these, but we
        # don't crash on a malformed publish.
        logger.warning(
            "workflows._on_event missing_envelope_fields event_type=%r org_id=%r",
            event_type,
            org_id,
        )
        return

    if not isinstance(org_id, uuid.UUID):
        try:
            org_id = uuid.UUID(str(org_id))
        except (ValueError, TypeError):
            logger.warning("workflows._on_event malformed_org_id org_id=%r", org_id)
            return

    contact_id_raw = envelope.get("contact_id")
    contact_id: uuid.UUID | None = None
    if contact_id_raw is not None:
        try:
            contact_id = uuid.UUID(str(contact_id_raw))
        except (ValueError, TypeError):
            contact_id = None

    event_id = envelope.get("event_id")
    event_id_str = str(event_id) if event_id is not None else None

    async with async_session() as session:
        token = set_context(RequestContext(org_id=org_id, user_id=None))
        try:
            # workflow-sequences Step 8 — first end the runs this event
            # stops (lead won / lost, reply, invoice paid, …).
            await _end_runs_for_stop_event(
                session,
                org_id=org_id,
                event_type=event_type,
                contact_id=contact_id,
                envelope=envelope,
            )
            if event_type == LEAD_UNTAGGED:
                await _end_runs_for_removed_tag(session, org_id=org_id, envelope=envelope)
            workflows = await _da.list_active_workflows_for_event(
                session, org_id=org_id, event_type=event_type
            )
            # Step 11 — also resume any parked wait_for_event nodes
            # whose event_type + contact_id matches this publish.
            # Runs on every event, independent of the trigger-match
            # path; one event may both start new runs AND resume
            # existing ones for different workflows.
            await _resume_matching_waits(
                session,
                org_id=org_id,
                event_type=event_type,
                contact_id=contact_id,
            )
        finally:
            reset_context(token)

        if not workflows:
            return

        # Build the trigger payload — strip the bus's envelope keys
        # and pass the rest as the run's trigger_payload. We keep
        # ``contact_id`` + ``event_id`` in the payload too so the
        # action handlers can reference them via variable resolution.
        trigger_payload = {k: v for k, v in envelope.items() if k not in ("event_type", "org_id")}

        for workflow in workflows:
            try:
                # Step 6 — evaluate the trigger node's conditions
                # against the published envelope BEFORE any DB writes
                # land. A False verdict → log the rejection + skip
                # enrolment. No run row + no step_run row is created
                # (the spec's "audit row in step_runs" breadcrumb
                # would require a schema change since step_runs.run_id
                # is NOT NULL; the v1 surface is the log line, the
                # Step-19 diagnostics view will lift it when ready).
                if not _trigger_conditions_match(workflow, trigger_payload):
                    logger.info(
                        "workflows._on_event condition_failed org=%s "
                        "workflow=%s event=%s contact=%s",
                        org_id,
                        workflow.id,
                        event_type,
                        contact_id,
                    )
                    continue

                effective_workflow = await _split_for_ab(
                    session, workflow=workflow, contact_id=contact_id
                )
                await _maybe_start_run(
                    session,
                    workflow=effective_workflow,
                    contact_id=contact_id,
                    trigger_event_id=event_id_str,
                    trigger_payload=trigger_payload,
                    event_type=event_type,
                )
            except Exception:
                logger.exception(
                    "workflows._on_event start_run_failed org=%s workflow=%s event=%s",
                    org_id,
                    workflow.id,
                    event_type,
                )


async def _maybe_start_run(
    session,
    *,
    workflow: Workflow,
    contact_id: uuid.UUID | None,
    trigger_event_id: str | None,
    trigger_payload: dict[str, Any],
    event_type: str | None = None,
) -> None:
    """Re-enrollment + idempotency gate. Calls
    :func:`core.workflows.engine.start_run` when the gate opens;
    otherwise logs the refusal at INFO so operators can trace
    "why didn't my workflow fire?" via the Step 19 diagnostics
    surface.

    A run started by a core ``lead.*`` / ``invoice.*`` event records
    that record (workflow-sequences Step 7); a lead-triggered
    workflow's "once" / "daily" rule then counts per lead, so a
    person's second lead gets its own sequence (owner decision O1).

    The check and ``start_run``'s insert share one transaction under an
    advisory lock on (workflow, record), so two events for the same
    record arriving together enrol it once."""
    from src.app.core.workflows import engine

    entity = await _resolve_entity(
        session, org_id=workflow.org_id, event_type=event_type, payload=trigger_payload
    )
    dedupe_entity = entity if entity and entity[0] == stop_rules.ENTITY_LEAD else None

    lock_key = _enrolment_lock_key(dedupe_entity, contact_id, trigger_event_id)
    if lock_key is not None:
        await _da.lock_enrolment(session, workflow_id=workflow.id, key=lock_key)

    refusal = await _enrolment_refusal(
        session,
        workflow=workflow,
        contact_id=contact_id,
        trigger_event_id=trigger_event_id,
        dedupe_entity=dedupe_entity,
    )
    if refusal is not None:
        logger.info(
            "workflows._maybe_start_run %s workflow=%s contact=%s event_id=%s",
            refusal,
            workflow.id,
            contact_id,
            trigger_event_id,
        )
        # Release the lock now — the gate only read. Workflows match in
        # no fixed order, so holding it while taking the next workflow's
        # lock could deadlock with a concurrent event for the same record.
        await session.commit()
        return

    await engine.start_run(
        session,
        workflow=workflow,
        contact_id=contact_id,
        trigger_event_id=trigger_event_id,
        trigger_payload=trigger_payload,
        entity=entity,
    )


async def _end_runs_for_removed_tag(
    session, *, org_id: uuid.UUID, envelope: dict[str, Any]
) -> None:
    """A tag left the person behind an open lead: end that lead's "Lead
    tagged" runs whose trigger no longer matches any tag the person still
    has. A run whose workflow also starts on another tag they kept goes
    on. Commits."""
    ref = stop_rules.entity_ref(LEAD_UNTAGGED, envelope)
    if ref is None:
        return
    runs = await _da.list_active_lead_runs_for_trigger(
        session, org_id=org_id, lead_id=ref[1], event_type=LEAD_TAGGED
    )
    if not runs:
        return
    remaining = (envelope.get("contact") or {}).get("tags") or []
    payload = {k: v for k, v in envelope.items() if k not in ("event_type", "org_id")}
    to_end = [
        run_id
        for run_id, workflow in runs
        if not any(_trigger_conditions_match(workflow, {**payload, "tag": t}) for t in remaining)
    ]
    ended = await _da.end_runs_by_id(
        session,
        org_id=org_id,
        run_ids=to_end,
        end_reason=TAG_REMOVED_REASON,
        now=datetime.now(UTC),
    )
    await session.commit()
    if ended:
        logger.info(
            "workflows.tag_removed ended org=%s lead=%s tag=%s runs=%d",
            org_id,
            ref[1],
            envelope.get("tag"),
            len(ended),
        )


def _enrolment_lock_key(
    dedupe_entity: tuple[str, uuid.UUID] | None,
    contact_id: uuid.UUID | None,
    trigger_event_id: str | None,
) -> str | None:
    """The record the re-enrolment rule counts by — the lead for
    lead-triggered workflows, else the contact; the event itself when
    the run has neither (replay dedupe only)."""
    if dedupe_entity is not None:
        return f"{dedupe_entity[0]}:{dedupe_entity[1]}"
    if contact_id is not None:
        return f"contact:{contact_id}"
    if trigger_event_id is not None:
        return f"event:{trigger_event_id}"
    return None


async def _enrolment_refusal(
    session,
    *,
    workflow: Workflow,
    contact_id: uuid.UUID | None,
    trigger_event_id: str | None,
    dedupe_entity: tuple[str, uuid.UUID] | None,
) -> str | None:
    """Why this enrolment is refused, or None to start the run."""
    # 1) Idempotency on (workflow_id, trigger_event_id) — replays
    # of the same publish drop here. Wins over re-enrollment
    # because publishers usually re-publish on retries.
    if trigger_event_id is not None:
        existing = await _da.find_existing_run(
            session,
            workflow_id=workflow.id,
            contact_id=contact_id,
            trigger_event_id=trigger_event_id,
        )
        if existing is not None:
            return "dedupe_replay"

    # 2) Re-enrollment rule. Skipped entirely when contact_id is
    # None — workflows with no contact dimension (time.daily_tick)
    # always create a fresh run. `never` always enrols.
    if contact_id is None:
        return None
    rule = workflow.re_enrollment_rule
    if rule == WorkflowReEnrollmentRule.once:
        existing = await _da.find_existing_run(
            session,
            workflow_id=workflow.id,
            contact_id=contact_id,
            entity=dedupe_entity,
        )
        return "dedupe_once" if existing is not None else None
    if rule == WorkflowReEnrollmentRule.daily:
        today_utc_midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        existing = await _da.find_existing_run(
            session,
            workflow_id=workflow.id,
            contact_id=contact_id,
            since_started_at=today_utc_midnight,
            entity=dedupe_entity,
        )
        return "dedupe_daily" if existing is not None else None
    return None


async def _end_runs_for_stop_event(
    session,
    *,
    org_id: uuid.UUID,
    event_type: str,
    contact_id: uuid.UUID | None,
    envelope: dict[str, Any],
) -> None:
    """End active runs whose workflow stops on ``event_type``: record
    rules (lead won / lost, invoice paid) match runs about the event's
    lead / invoice; contact rules (replied, bounced, meeting booked)
    match the event's contact. One statement per matching rule, scoped
    to the server-resolved ``org_id``; commits."""
    from src.app.core.workflows.models import WorkflowRunOutcome, WorkflowRunStatus

    now = datetime.now(UTC)
    for rule in stop_rules.RULES.values():
        if event_type not in rule.events:
            continue
        entity = stop_rules.entity_ref(event_type, envelope) if rule.entity else None
        if (rule.entity and entity is None) or (not rule.entity and contact_id is None):
            continue
        goal = rule.outcome == "goal_reached"
        ended = await _da.end_runs_for_stop_rule(
            session,
            org_id=org_id,
            rule_key=rule.key,
            entity=entity,
            contact_id=contact_id,
            status=WorkflowRunStatus.completed if goal else WorkflowRunStatus.canceled,
            outcome=WorkflowRunOutcome.goal_reached if goal else WorkflowRunOutcome.canceled,
            now=now,
        )
        await session.commit()
        if ended:
            logger.info(
                "workflows.stop_rule ended org=%s rule=%s event=%s runs=%d",
                org_id,
                rule.key,
                event_type,
                len(ended),
            )


async def _resolve_entity(
    session,
    *,
    org_id: uuid.UUID,
    event_type: str | None,
    payload: dict[str, Any],
) -> tuple[str, uuid.UUID] | None:
    """The lead / invoice a core event is about, only when that record
    exists in ``org_id`` — an id in the payload is never trusted on its
    own (``custom.*`` events never get one)."""
    ref = stop_rules.entity_ref(event_type, payload)
    if ref is None:
        return None
    kind, record_id = ref
    if kind == stop_rules.ENTITY_LEAD:
        from src.app.core.leads import data_access as leads_da

        record = await leads_da.get_lead_by_id(session, record_id)
    else:
        from src.app.core.billing import data_access as billing_da

        record = await billing_da.get_invoice_by_id(session, record_id)
    return ref if record is not None and record.org_id == org_id else None


def _trigger_conditions_match(workflow: Workflow, payload: dict[str, Any]) -> bool:
    """Step 6 — evaluate the trigger node's ``config.conditions``
    against the published envelope. Empty / missing conditions
    evaluate to True (the "always match" default for fresh
    workflows + the seeded defaults). Malformed conditions
    evaluate to False via ``evaluate_safe`` — one bad workflow
    can't poison every event publish."""
    graph = workflow.graph or {}
    nodes = graph.get("nodes") or []
    trigger_node = next(
        (n for n in nodes if str(n.get("type", "")).startswith("trigger")),
        None,
    )
    if trigger_node is None:
        # Defensive — should be caught at validation time, but if a
        # workflow somehow loses its trigger we fail closed.
        return False

    conditions = (trigger_node.get("config") or {}).get("conditions")
    if conditions is None or conditions == {}:
        return True
    return evaluate_safe(_fold_tag_conditions(conditions), _fold_tag_payload(payload))


#: Payload paths that hold tags. Tags match regardless of case — a lead
#: tagged "website development" starts a workflow picked as "Website
#: Development" (staff type tags freely; the picker only suggests).
_TAG_PATHS = frozenset({"tag", "lead_tags", "contact.tags"})


def _fold(value: Any) -> Any:
    if isinstance(value, str):
        return value.casefold()
    if isinstance(value, list):
        return [v.casefold() if isinstance(v, str) else v for v in value]
    return value


def _fold_tag_conditions(node: Any) -> Any:
    """The condition with every tag comparison value case-folded."""
    if isinstance(node, list):
        return [_fold_tag_conditions(child) for child in node]
    if not isinstance(node, dict):
        return node
    if node.get("path") in _TAG_PATHS and "value" in node:
        return {**node, "value": _fold(node["value"])}
    return {
        key: _fold_tag_conditions(value) if key in ("all", "any", "not") else value
        for key, value in node.items()
    }


def _fold_tag_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """The event payload with its tag values case-folded."""
    folded = dict(payload)
    for key in ("tag", "lead_tags"):
        if key in folded:
            folded[key] = _fold(folded[key])
    contact = folded.get("contact")
    if isinstance(contact, dict) and "tags" in contact:
        folded["contact"] = {**contact, "tags": _fold(contact["tags"])}
    return folded


async def _split_for_ab(
    session: AsyncSession,
    *,
    workflow: Workflow,
    contact_id: uuid.UUID | None,
) -> Workflow:
    """A/B sibling split — delegates to
    :func:`core.workflows.ab_testing.enroll_with_ab_split`.

    Step 18 wires the real deterministic split: when the workflow is
    paired (``ab_paired_workflow_id`` set), the contact is hashed
    against the pair key to pick A or B; otherwise the workflow is
    returned unchanged.
    """
    from src.app.core.workflows.ab_testing import enroll_with_ab_split

    return await enroll_with_ab_split(session, workflow=workflow, contact_id=contact_id)


def register_subscribers() -> None:
    """Register :func:`_on_event` as a wildcard bus subscriber.
    Idempotent — the bus's ``subscribe_all`` guards against duplicate
    handler references. Wildcard is required so per-org custom events
    (published as ``custom.<key>``) route into the workflow matcher
    without a per-event subscription bootstrap."""
    events_bus.subscribe_all(_on_event)
    logger.info("workflows.trigger_handlers registered wildcard handler")


def unregister_subscribers() -> None:
    """Test helper — drop the wildcard subscription. Production never
    calls this; subscribers register at app-start and stay
    registered for the process lifetime."""
    events_bus.unsubscribe_all(_on_event)


async def _resume_matching_waits(
    session,
    *,
    org_id: uuid.UUID,
    event_type: str,
    contact_id: uuid.UUID | None,
) -> None:
    """Step 11 — find every parked ``flow_control.wait_for_event``
    node whose event_type + contact_id matches the incoming event +
    resume the run on the ``event_received`` outbound edge.

    The DAL's ``find_waits_for_event`` already filters out expired
    waits via the partial index — so a hair-late event whose
    ``expires_at`` already lapsed won't double-fire alongside the
    beat sweep's timeout path. The sweep handles that wait
    exclusively.
    """
    from datetime import datetime

    from src.app.core.workflows import engine as workflows_engine

    now = datetime.now(UTC)
    matches = await _da.find_waits_for_event(
        session,
        org_id=org_id,
        event_type=event_type,
        contact_id=contact_id,
        now=now,
    )

    for wait in matches:
        # ``resume_run`` claims the run and deletes the wait row in one
        # transaction, so a concurrent event publish (or the timeout
        # sweep) can't resume the same run twice.
        try:
            await workflows_engine.resume_run(
                wait.run_id,
                output_edge_label="event_received",
                wait_id=wait.id,
                node_id=wait.node_id,
            )
        except Exception:
            logger.exception(
                "workflows._resume_matching_waits resume_failed wait=%s run=%s",
                wait.id,
                wait.run_id,
            )


__all__ = [
    "register_subscribers",
    "unregister_subscribers",
]
