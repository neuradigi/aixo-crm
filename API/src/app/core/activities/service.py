"""Service layer for the activities timeline.

Three public entry points:

- **``log(...)``** — internal helper for any module to record an event
  on any entity. Best-effort by contract: it opens its own session,
  commits in isolation from the caller's transaction, and traps every
  exception so a timeline failure can never break the parent flow.
  This mirrors ``audit.log`` and gives the same "fire and forget"
  guarantee modules elsewhere already depend on.

- **``record_in_session(...)``** — same row shape as ``log``, but
  attaches the row to the caller's session and commits nothing. Used
  by sibling modules (e.g. appointments) that need the activity row
  to ride the same transaction as their primary write so a parent
  rollback also rolls back the activity.

- **``list_activities(...)``** — paginated read for one entity's
  timeline, latest first. Used by the HTTP router and any future
  in-process consumer.

Tenant scoping is automatic: ``log()`` reads ``org_id`` from the active
``RequestContext`` when callers don't pass one (the auth login path
passes it explicitly because the context isn't populated yet);
``list_activities()`` runs through the ORM, which auto-applies the
tenant filter.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.activities import data_access as _da
from src.app.core.activities.models import Activity, ActivityType
from src.app.core.appointments.models import Appointment
from src.app.core.contacts.models import Contact
from src.app.core.leads.constants import LEAD_SOURCE_LABELS
from src.app.core.leads.models import Lead
from src.app.core.tasks.models import Task
from src.app.core.walk_ins.models import WalkIn
from src.app.shared.context import get_context
from src.app.shared.db import async_session

logger = logging.getLogger(__name__)


# Dispatch table for the `last_activity_at` denormalisation hook.
# Each parent entity that wants its `last_activity_at` column kept
# fresh on every activity insert registers itself here.
_LAST_ACTIVITY_TABLES: dict[str, type] = {
    "contact": Contact,
    "lead": Lead,
    "walk_in": WalkIn,
    "appointment": Appointment,
    "task": Task,
}


async def _bump_last_activity(
    session: AsyncSession,
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    timestamp: datetime,
) -> None:
    """Resolve the parent table from the dispatch map and bump its
    ``last_activity_at`` via the DAL. Best-effort: a failure here is
    logged and swallowed; the activity row is the authoritative log
    and the column is just a fast-path read.

    Caller is responsible for committing the session. We deliberately
    do NOT commit inside this helper so the bump rides on the same
    transaction as the activity insert when called from ``create_note``,
    and on the dedicated short-lived session opened by ``log()``.
    """
    table = _LAST_ACTIVITY_TABLES.get(entity_type)
    if table is None:
        return
    try:
        await _da.bump_last_activity(
            session,
            table=table,
            entity_id=entity_id,
            timestamp=timestamp,
        )
    except Exception:
        logger.exception(
            "last_activity_at bump failed (entity_type=%s, entity_id=%s)",
            entity_type,
            entity_id,
        )


async def log(
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    type: ActivityType,
    payload: dict[str, Any] | None = None,
    user_id: uuid.UUID | None = None,
    org_id: uuid.UUID | None = None,
) -> None:
    """Append one activity row. Never raises.

    ``org_id`` / ``user_id`` fall back to ``RequestContext`` when not
    passed, same convention as ``audit.log``. If no org is resolvable,
    the row is dropped silently (we have nothing to attach it to).
    """
    ctx = get_context()
    resolved_org_id = org_id if org_id is not None else ctx.org_id
    resolved_user_id = user_id if user_id is not None else ctx.user_id
    if resolved_org_id is None:
        return

    try:
        async with async_session() as session:
            activity = _da.insert_activity(
                session,
                org_id=resolved_org_id,
                entity_type=entity_type,
                entity_id=entity_id,
                type=type,
                payload=payload,
                user_id=resolved_user_id,
            )
            await session.flush()
            await _bump_last_activity(
                session,
                entity_type=entity_type,
                entity_id=entity_id,
                timestamp=activity.created_at,
            )
            await session.commit()
    except Exception:
        logger.exception("activities.log failed (entity_type=%s, type=%s)", entity_type, type)


async def record_in_session(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    entity_type: str,
    entity_id: uuid.UUID,
    type: ActivityType,
    payload: dict[str, Any] | None = None,
    user_id: uuid.UUID | None = None,
) -> Activity:
    """Add one activity row to the supplied session and bump the
    parent's ``last_activity_at``. Caller commits.

    Use this when the activity must ride the same transaction as the
    primary write (e.g. appointment reschedule / reassign): a rollback
    of the primary also rolls back the activity. ``log()`` is the
    fire-and-forget alternative for cases where the activity is purely
    informational.
    """
    activity = _da.insert_activity(
        session,
        org_id=org_id,
        entity_type=entity_type,
        entity_id=entity_id,
        type=type,
        payload=payload,
        user_id=user_id,
    )
    await session.flush()
    await _bump_last_activity(
        session,
        entity_type=entity_type,
        entity_id=entity_id,
        timestamp=activity.created_at,
    )
    return activity


async def list_activities(
    session: AsyncSession,
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    page: int = 1,
    size: int = 50,
) -> tuple[list[Activity | dict[str, Any]], int]:
    """Return (rows, total) for one entity's timeline, latest first.

    A lead's timeline is its whole story for that inquiry
    (:func:`_list_lead_timeline`), not only the rows stored on the lead.

    Tenant scoping is automatic via the ORM filter on ``TenantScoped``.
    """
    if entity_type == "lead":
        timeline = await _list_lead_timeline(session, lead_id=entity_id, page=page, size=size)
        if timeline is not None:
            return timeline
    return await _da.list_activities_for_entity(
        session,
        entity_type=entity_type,
        entity_id=entity_id,
        page=page,
        size=size,
    )


async def _list_lead_timeline(
    session: AsyncSession, *, lead_id: uuid.UUID, page: int, size: int
) -> tuple[list[Activity | dict[str, Any]], int] | None:
    """Everything a rep needs on one lead: its own entries; what was
    logged on its contact (and the contact's appointments — a site visit
    is booked on the person) since the lead was created; a first "Lead
    created from <source>" entry; and each workflow run about it with
    its steps (done / skipped and why). None when the lead isn't found.

    Each source is read newest-first up to the end of the requested
    page, merged and sliced, so paging stays exact."""
    from src.app.core.leads import data_access as leads_da
    from src.app.core.workflows import data_access as workflows_da

    lead = await leads_da.get_lead_by_id(session, lead_id)
    if lead is None:
        return None
    window = page * size
    activities, activities_total = await _da.list_lead_timeline_activities(
        session,
        lead_id=lead.id,
        contact_id=lead.contact_id,
        since=lead.created_at,
        limit=window,
    )
    runs, runs_total = await workflows_da.list_runs_for_lead(
        session,
        org_id=lead.org_id,
        lead_id=lead.id,
        contact_id=lead.contact_id,
        since=lead.created_at,
        limit=window,
    )
    steps = await workflows_da.list_step_runs_for_runs(
        session, org_id=lead.org_id, run_ids=[run.id for run, _, _ in runs]
    )
    steps_by_run: dict[uuid.UUID, list[Any]] = {}
    for step in steps:
        steps_by_run.setdefault(step.run_id, []).append(step)

    items: list[Activity | dict[str, Any]] = [
        *activities,
        *(
            _workflow_run_entry(lead, run, name, graph, steps_by_run.get(run.id, []))
            for run, name, graph in runs
        ),
        _lead_created_entry(lead),
    ]
    items.sort(key=_entry_time, reverse=True)
    start = (page - 1) * size
    return items[start : start + size], activities_total + runs_total + 1


def _entry_time(item: Activity | dict[str, Any]) -> datetime:
    return item["created_at"] if isinstance(item, dict) else item.created_at


def _lead_created_entry(lead: Lead) -> dict[str, Any]:
    """The timeline's first row: where the lead came from (and the form
    or campaign, when the attribution names one)."""
    attribution = lead.attribution or {}
    detail = attribution.get("form_name") or attribution.get("campaign_name")
    text = f"Lead created from {LEAD_SOURCE_LABELS.get(lead.source, lead.source.value)}"
    if detail:
        text = f"{text} — {detail}"
    return {
        "id": lead.id,
        "org_id": lead.org_id,
        "entity_type": "lead",
        "entity_id": lead.id,
        "type": "created",
        "payload": {"text": text, "source": lead.source.value},
        "user_id": None,
        "created_at": lead.created_at,
    }


def _workflow_run_entry(
    lead: Lead, run: Any, workflow_name: str, graph: dict[str, Any], steps: list[Any]
) -> dict[str, Any]:
    """One timeline row per workflow run: the workflow's name and each
    step it ran (the trigger left out), labelled as on the canvas. A
    step recorded twice in a row (a wait parks, then resumes) shows
    once, with its final result."""
    nodes = {
        node["id"]: node
        for node in graph.get("nodes") or []
        if isinstance(node, dict) and isinstance(node.get("id"), str)
    }
    step_rows: list[dict[str, Any]] = []
    previous_node: str | None = None
    for step in steps:
        node = nodes.get(step.node_id) or {}
        node_type = str(node.get("type") or "")
        if node_type.startswith("trigger"):
            continue
        label = node.get("label") or (node.get("config") or {}).get("label") or node_type
        row = {
            "label": label or step.node_id,
            "status": step.status.value,
            "skip_reason": step.skip_reason,
        }
        if step.node_id == previous_node:
            step_rows[-1] = row
        else:
            step_rows.append(row)
        previous_node = step.node_id
    return {
        "id": run.id,
        "org_id": run.org_id,
        "entity_type": "lead",
        "entity_id": lead.id,
        "type": "workflow",
        "payload": {
            "workflow_id": str(run.workflow_id),
            "workflow_name": workflow_name,
            "run_id": str(run.id),
            "status": run.status.value,
            "steps": step_rows,
        },
        "user_id": run.triggered_by_user_id,
        "created_at": run.started_at,
    }


async def create_note(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    entity_type: str,
    entity_id: uuid.UUID,
    text: str,
) -> Activity:
    """Synchronous-within-request note creation used by the HTTP router.

    Distinct from ``log()`` because the HTTP path needs to return the
    persisted row (id, created_at) to the caller. Runs inside the
    request's ``AsyncSession`` so the row is visible to the same
    transaction's follow-up reads if any.
    """
    activity = _da.insert_activity(
        session,
        org_id=org_id,
        entity_type=entity_type,
        entity_id=entity_id,
        type=ActivityType.note,
        payload={"text": text},
        user_id=user_id,
    )
    await session.flush()
    await _bump_last_activity(
        session,
        entity_type=entity_type,
        entity_id=entity_id,
        timestamp=activity.created_at,
    )
    await session.commit()
    await session.refresh(activity)
    await _publish_note_added(session, org_id=org_id, note=activity)
    return activity


async def _publish_note_added(session: AsyncSession, *, org_id: uuid.UUID, note: Activity) -> None:
    """``note.added`` for a note a person wrote through the notes API, so
    a workflow can react to it. Notes the system writes (duplicate
    submissions, auto-routing…) go through ``log`` and don't fire it.
    Never raises — the note is already saved."""
    try:
        from src.app.core.events.bus import publish as events_publish

        contact_id: uuid.UUID | None = None
        if note.entity_type == "contact":
            contact_id = note.entity_id
        else:
            table = _LAST_ACTIVITY_TABLES.get(note.entity_type)
            if table is not None and hasattr(table, "contact_id"):
                contact_id = await _da.get_contact_id_of(
                    session, table=table, entity_id=note.entity_id
                )
        payload: dict[str, Any] = {
            "contact_id": str(contact_id) if contact_id else None,
            "note": {
                "id": str(note.id),
                "text": (note.payload or {}).get("text"),
                "entity_type": note.entity_type,
                "entity_id": str(note.entity_id),
                "author_user_id": str(note.user_id) if note.user_id else None,
            },
        }
        if note.entity_type == "lead":
            payload["lead_id"] = str(note.entity_id)
        await events_publish("note.added", payload, org_id=org_id, event_id=f"note_added:{note.id}")
    except Exception:
        logger.exception("activities.publish_note_added failed org=%s note=%s", org_id, note.id)
