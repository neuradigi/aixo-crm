"""Data-access layer for the appointments module.

Pure query helpers — no transactions, no commits, no business
validations. Leaf module; never imports a ``service.py``.

Operations:

  * ``get_appointment_by_id`` — single-row read.
  * ``get_contact_name`` / ``contact_exists`` — cross-module lookups
    against ``tbl_contacts`` for appointment validation + notification
    body composition. Kept here (vs in contacts DAL) because they're
    appointments-specific shapes — narrow column projection and
    existence check, not the canonical "hydrate a contact" call.
  * ``find_overlapping_appointments`` — SQL pre-filter for the
    conflict-check service. Returns candidates with
    ``scheduled_at < new_end``; service does the Python end-time
    comparison.
  * ``list_appointments_query`` — calendar / list read, no pagination.
  * ``user_has_active_membership`` — verification query for the
    reassign target check (User ⋈ OrganizationMember).

The ``_SORT_COLUMNS`` whitelist lives here because the service-level
``Literal`` already prevents arbitrary attribute access; the column
mapping is just plumbing.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.appointments.models import Appointment, AppointmentStatus
from src.app.core.contacts.models import Contact
from src.app.core.users.models import OrganizationMember, User

_SORT_COLUMNS = {
    "scheduled_at": Appointment.scheduled_at,
    "created_at": Appointment.created_at,
    "last_activity_at": Appointment.last_activity_at,
}


async def get_appointment_by_id(
    session: AsyncSession, appointment_id: uuid.UUID
) -> Appointment | None:
    """Single-row read by PK. ``None`` on miss (or cross-tenant — the
    ORM filter applies)."""
    result = await session.execute(select(Appointment).where(Appointment.id == appointment_id))
    return result.scalar_one_or_none()


def insert_appointment(session: AsyncSession, appointment: Appointment) -> None:
    """Register an already-constructed Appointment for INSERT. Caller
    commits."""
    session.add(appointment)


async def delete_appointment(session: AsyncSession, appointment: Appointment) -> None:
    """Mark an Appointment row for DELETE. Caller commits."""
    await session.delete(appointment)


async def get_contact_name(session: AsyncSession, contact_id: uuid.UUID) -> str | None:
    """Narrow-column projection of ``tbl_contacts.full_name`` for the
    notification body. ``None`` when the contact was deleted between
    the appointment write and the post-commit notification."""
    return (
        await session.execute(select(Contact.full_name).where(Contact.id == contact_id))
    ).scalar_one_or_none()


async def contact_exists(session: AsyncSession, contact_id: uuid.UUID) -> bool:
    """Existence check used by the appointment-create validator. The
    full hydrate isn't needed — the caller just decides 422 vs proceed."""
    row = (
        await session.execute(select(Contact.id).where(Contact.id == contact_id))
    ).scalar_one_or_none()
    return row is not None


async def find_overlapping_appointments(
    session: AsyncSession,
    *,
    assigned_to_id: uuid.UUID,
    scheduled_at_lt: datetime,
    non_blocking_statuses: Sequence[AppointmentStatus],
    exclude_id: uuid.UUID | None = None,
) -> list[Appointment]:
    """SELECT candidates whose ``scheduled_at`` falls before the
    proposed new end-time, for the same assignee, excluding statuses
    that don't block (cancelled / no_show) and an optional row to
    exclude (used by the rescheduler so the row doesn't conflict with
    itself).

    Service does the Python end-time check on each candidate.
    """
    stmt = (
        select(Appointment)
        .where(Appointment.assigned_to_id == assigned_to_id)
        .where(Appointment.status.not_in(non_blocking_statuses))
        .where(Appointment.scheduled_at < scheduled_at_lt)
    )
    if exclude_id is not None:
        stmt = stmt.where(Appointment.id != exclude_id)
    return list((await session.execute(stmt)).scalars().all())


async def list_appointments_query(
    session: AsyncSession,
    *,
    from_dt: datetime | None = None,
    to_dt: datetime | None = None,
    assigned_to: uuid.UUID | None = None,
    status_filter: AppointmentStatus | None = None,
    sort: Literal["scheduled_at", "created_at", "last_activity_at"] = "scheduled_at",
    order: Literal["asc", "desc"] = "asc",
    limit: int | None = None,
    offset: int = 0,
) -> list[Appointment]:
    """Calendar / list read. ``limit`` / ``offset`` page the open-ended
    list view; calendar reads pass a bounded ``[from, to)`` window and
    no limit. The ``id`` tiebreaker keeps offset pages stable.

    ``last_activity_at`` ordering appends ``NULLS LAST`` so
    never-touched rows sink to the bottom in either direction.
    Default ``scheduled_at asc`` matches the prior calendar default
    (upcoming first).
    """
    filters: list[Any] = []
    if from_dt is not None:
        filters.append(Appointment.scheduled_at >= from_dt)
    if to_dt is not None:
        filters.append(Appointment.scheduled_at < to_dt)
    if assigned_to is not None:
        filters.append(Appointment.assigned_to_id == assigned_to)
    if status_filter is not None:
        filters.append(Appointment.status == status_filter)

    stmt = select(Appointment)
    if filters:
        stmt = stmt.where(and_(*filters))

    sort_col = _SORT_COLUMNS[sort]
    if sort == "last_activity_at":
        primary = sort_col.asc().nulls_last() if order == "asc" else sort_col.desc().nulls_last()
    else:
        primary = sort_col.asc() if order == "asc" else sort_col.desc()
    stmt = stmt.order_by(primary, Appointment.id.asc())
    if limit is not None:
        stmt = stmt.limit(limit).offset(offset)

    return list((await session.execute(stmt)).scalars().all())


async def find_due_for_reminder(
    session: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
    minutes_before: int,
) -> list[Appointment]:
    """Return every :class:`Appointment` whose ``scheduled_at`` falls
    inside ``[window_start, window_end)``, whose status is
    ``scheduled`` (the only state that warrants a reminder — cancelled
    / no_show / completed don't) and whose ``minutes_before`` reminder
    hasn't been sent yet.

    Used by ``core.appointments.tasks.scan_for_reminders`` to drive the
    24h + 1h reminder events. The Celery scanner is cross-tenant — it
    opens a session WITHOUT setting ``RequestContext.org_id`` so the
    ``do_orm_execute`` tenant filter is a no-op + the scan returns
    every org's rows in one pass. The consumer then reads ``appt.org_id``
    off each row + supplies it when publishing.
    """
    stmt = (
        select(Appointment)
        .where(Appointment.status == AppointmentStatus.scheduled)
        .where(Appointment.scheduled_at >= window_start)
        .where(Appointment.scheduled_at < window_end)
        .where(~Appointment.reminders_sent_minutes.any(minutes_before))
    )
    return list((await session.execute(stmt)).scalars().all())


async def claim_reminder(
    session: AsyncSession, *, appointment_id: uuid.UUID, minutes_before: int
) -> bool:
    """Atomically record the ``minutes_before`` reminder as sent. True
    only for the caller that added it — False when it was already
    there or the appointment is no longer ``scheduled``."""
    stmt = (
        update(Appointment)
        .where(Appointment.id == appointment_id)
        .where(Appointment.status == AppointmentStatus.scheduled)
        .where(~Appointment.reminders_sent_minutes.any(minutes_before))
        .values(
            reminders_sent_minutes=func.array_append(
                Appointment.reminders_sent_minutes, minutes_before
            )
        )
        .returning(Appointment.id)
        .execution_options(synchronize_session=False)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def list_appointments_by_ids_in_org(
    session: AsyncSession,
    *,
    ids: list[uuid.UUID],
    org_id: uuid.UUID,
) -> list[Appointment]:
    """Batched hydrate for the bulk-op paths. Empty ``ids`` short-
    circuits without a round-trip. Explicit ``org_id`` predicate
    belts the RLS policy — same shape as
    ``leads.list_leads_by_ids_in_org`` /
    ``tasks.list_tasks_by_ids_in_org`` /
    ``walk_ins.list_walk_ins_by_ids_in_org``.

    Prior versions of ``bulk_reassign_appointments`` /
    ``bulk_cancel_appointments`` walked ``ids`` and called
    ``get_appointment_by_id`` per iteration — one SELECT per row
    against the router's 200-cap. This is the one-shot version the
    service now uses; the two-pass cancel path also reuses the same
    hydrated list for its post-commit event publish so we don't
    re-fetch a second time.
    """
    if not ids:
        return []
    result = await session.execute(
        select(Appointment).where(Appointment.org_id == org_id, Appointment.id.in_(ids))
    )
    return list(result.scalars().all())


async def user_has_active_membership(
    session: AsyncSession, *, org_id: uuid.UUID, user_uuid: uuid.UUID
) -> bool:
    """True when ``user_uuid`` resolves to a User whose
    ``OrganizationMember`` row is active in ``org_id``. Used by reassign
    target validation — same join + check the contacts/leads/walk-ins
    reassigners use to keep the cross-tenant guard uniform across
    modules."""
    result = await session.execute(
        select(OrganizationMember.id)
        .join(User, User.id == OrganizationMember.user_member_id)
        .where(
            User.legacy_uuid == user_uuid,
            OrganizationMember.organization_id == org_id,
            OrganizationMember.is_active.is_(True),
        )
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


__all__ = [
    "claim_reminder",
    "contact_exists",
    "delete_appointment",
    "find_due_for_reminder",
    "find_overlapping_appointments",
    "get_appointment_by_id",
    "get_contact_name",
    "insert_appointment",
    "list_appointments_by_ids_in_org",
    "list_appointments_query",
    "user_has_active_membership",
]
