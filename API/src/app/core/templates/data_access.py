"""Data-access layer for the central template library.

Pure query helpers — no transactions, no audit, no commits. Leaf
module; never imports a ``service.py``.

Three concerns, kept in one file per the project's layered-architecture
spec (manager-locked 2026-06-25):

  * ``tbl_message_templates``     — lookups + filterable list
  * ``tbl_message_template_versions`` — version-history lookups
  * ``tbl_sms_dlt_templates``     — SMS-DLT extension lookups
    (companion writes live in :mod:`core.templates.sms_extension`)

Tenant scoping is applied automatically by the ``do_orm_execute``
listener on every SELECT, but we also pass ``org_id`` explicitly in
the WHERE clause as a belt to the suspenders — defends callers that
forget to set ``RequestContext.org_id`` (Celery tasks, scripts).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.conversations.models import ConversationChannel
from src.app.core.integrations.whatsapp.models import WhatsAppTemplate
from src.app.core.templates.models import (
    MessageTemplate,
    MessageTemplateReview,
    MessageTemplateVersion,
    TemplateDisplayStatus,
    TemplateExternalStatus,
    TemplateInternalStatus,
)
from src.app.core.templates.sms_extension import SMSDLTTemplate


def _as_list(v):
    """Normalise a single-or-list filter param to a list. ``None`` and
    empty lists both collapse to ``[]`` so callers can just check
    truthiness. Used by :func:`_apply_list_filters` so the router /
    service can accept either shape for ``channel`` / ``internal_status``
    / ``display_status`` without two branches per predicate."""
    if v is None:
        return []
    if isinstance(v, list):
        return v
    return [v]


# --- tbl_message_templates ----------------------------------------------


async def get_by_external_provider_id(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    external_provider_id: str,
) -> MessageTemplate | None:
    """Reverse lookup — given the provider's template id (Meta /
    SMS-DLT), return the central row in this org. Used by the Step-14
    status-sync path + the Meta webhook handler to update the central
    row's ``external_status`` when Meta fires a status_update event."""
    result = await session.execute(
        select(MessageTemplate).where(
            MessageTemplate.org_id == org_id,
            MessageTemplate.external_provider_id == external_provider_id,
        )
    )
    return result.scalar_one_or_none()


async def get_template(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    template_id: uuid.UUID,
) -> MessageTemplate | None:
    """Resolve a template by its UUID PK. ``None`` if missing or
    cross-tenant (callers translate to :class:`TemplateNotFound`)."""
    result = await session.execute(
        select(MessageTemplate).where(
            MessageTemplate.id == template_id,
            MessageTemplate.org_id == org_id,
        )
    )
    return result.scalar_one_or_none()


async def filter_template_ids_in_org(
    session: AsyncSession, *, org_id: uuid.UUID, template_ids: list[uuid.UUID]
) -> list[uuid.UUID]:
    """The entries of ``template_ids`` that are templates of ``org_id``.
    One query."""
    if not template_ids:
        return []
    result = await session.execute(
        select(MessageTemplate.id).where(
            MessageTemplate.id.in_(template_ids), MessageTemplate.org_id == org_id
        )
    )
    return list(result.scalars().all())


async def list_linked_for_update(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    template_ids: set[uuid.UUID],
    external_provider_ids: set[str],
) -> list[MessageTemplate]:
    """Central rows linked to a batch of WhatsApp rows — by the WA row's
    ``message_template_id``, or by ``external_provider_id`` for legacy
    rows whose link was never backfilled — in one read, locked
    ``FOR UPDATE`` in id order (same reasoning as the WA side's
    ``list_templates_for_update``)."""
    if not template_ids and not external_provider_ids:
        return []
    matches = []
    if template_ids:
        matches.append(MessageTemplate.id.in_(template_ids))
    if external_provider_ids:
        matches.append(MessageTemplate.external_provider_id.in_(external_provider_ids))
    result = await session.execute(
        select(MessageTemplate)
        .where(MessageTemplate.org_id == org_id, or_(*matches))
        .order_by(MessageTemplate.id)
        .with_for_update()
    )
    return list(result.scalars().all())


async def list_pending_meta_template_ids(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
) -> list[str]:
    """Meta template ids of this org's WhatsApp templates still in flux at
    Meta (central ``external_status`` ``pending`` or ``paused``) — what
    the 2-min sweep re-reads, one join instead of a lookup per template.

    ``rejected`` is NOT included on purpose — once Meta rejects, the
    operator must Resubmit to move it forward; the sweep would just poll
    a frozen value. ``approved`` rows are stable until Meta pauses or
    disables them, which the webhook and the hourly refresh pick up."""
    result = await session.execute(
        select(WhatsAppTemplate.meta_template_id)
        .join(
            MessageTemplate,
            and_(
                MessageTemplate.id == WhatsAppTemplate.message_template_id,
                MessageTemplate.org_id == WhatsAppTemplate.org_id,
            ),
        )
        .where(
            MessageTemplate.org_id == org_id,
            MessageTemplate.external_status.in_(
                (TemplateExternalStatus.pending, TemplateExternalStatus.paused)
            ),
            WhatsAppTemplate.meta_template_id.is_not(None),
        )
        .order_by(WhatsAppTemplate.meta_template_id)
    )
    return list(result.scalars().all())


async def list_orgs_with_pending_whatsapp_templates(session: AsyncSession) -> list[uuid.UUID]:
    """Orgs with a connected WhatsApp integration (token present) and at
    least one template still pending / paused at Meta — the 2-min sweep's
    worklist. Reads across tenants on purpose (Celery beat has no tenant
    context); raw SQL keeps the ORM tenant filter out. Returns ids only."""
    result = await session.execute(
        sql_text(
            """
            SELECT DISTINCT i.org_id
            FROM tbl_integrations i
            JOIN tbl_message_templates t
              ON t.org_id = i.org_id
             AND t.external_status IN ('pending', 'paused')
            WHERE i.provider = 'whatsapp'
              AND i.status = 'connected'
              AND i.access_token_enc IS NOT NULL
            """
        )
    )
    return [row.org_id for row in result]


async def list_for_channel(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    channel: ConversationChannel,
) -> list[MessageTemplate]:
    """Every template on ``channel`` in this org, archived included —
    the WhatsApp template sync reconciles against the whole name space
    because the ``(org_id, lower(name), channel)`` unique index spans
    archived rows too."""
    result = await session.execute(
        select(MessageTemplate).where(
            MessageTemplate.org_id == org_id,
            MessageTemplate.channel == channel,
        )
    )
    return list(result.scalars().all())


def _apply_list_filters(
    stmt: Select,
    *,
    org_id: uuid.UUID,
    channel: ConversationChannel | list[ConversationChannel] | None = None,
    internal_status: TemplateInternalStatus | list[TemplateInternalStatus] | None = None,
    external_status: TemplateExternalStatus | None = None,
    is_active: bool | None = None,
    q: str | None = None,
    display_status: TemplateDisplayStatus | list[TemplateDisplayStatus] | None = None,
    ids: list[uuid.UUID] | None = None,
) -> Select:
    """WHERE clauses shared by the library list, its total and the
    channel counts — one builder, so a count always equals the rows the
    list returns for the same filters. Multi-value filters are OR-ed
    within themselves and AND-ed with each other."""
    channels = _as_list(channel)
    internal_statuses = _as_list(internal_status)
    display_statuses = _as_list(display_status)

    stmt = stmt.where(MessageTemplate.org_id == org_id)
    if ids is not None:
        stmt = stmt.where(MessageTemplate.id.in_(ids))
    if channels:
        stmt = stmt.where(MessageTemplate.channel.in_(channels))
    else:
        # `ai_prompt` is an internal channel used exclusively by the
        # AI Assistants editor's "Preset" dropdown — the rows are
        # starter prompts, not sends. Excluding them by default keeps
        # the org's Templates library scoped to real customer-facing
        # templates. Callers that need them (the AI editor) pass
        # ``channel=ai_prompt`` explicitly and the branch above kicks in.
        stmt = stmt.where(MessageTemplate.channel != ConversationChannel.ai_prompt)
    if internal_statuses:
        stmt = stmt.where(MessageTemplate.internal_status.in_(internal_statuses))
    if external_status is not None:
        stmt = stmt.where(MessageTemplate.external_status == external_status)
    if is_active is not None:
        stmt = stmt.where(MessageTemplate.is_active.is_(is_active))
    if display_statuses:
        stmt = stmt.where(
            MessageTemplate.display_status.in_(
                [TemplateDisplayStatus(s).value for s in display_statuses]
            )
        )
    if q:
        pattern = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(MessageTemplate.name).like(pattern),
                func.lower(MessageTemplate.body_text).like(pattern),
            )
        )
    return stmt


async def list_templates(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    channel: ConversationChannel | list[ConversationChannel] | None = None,
    internal_status: TemplateInternalStatus | list[TemplateInternalStatus] | None = None,
    external_status: TemplateExternalStatus | None = None,
    is_active: bool | None = None,
    q: str | None = None,
    display_status: TemplateDisplayStatus | list[TemplateDisplayStatus] | None = None,
    ids: list[uuid.UUID] | None = None,
    limit: int = 50,
    offset: int = 0,
    sort: str = "updated",
) -> tuple[list[tuple[MessageTemplate, WhatsAppTemplate | None]], int]:
    """Filterable + paginated list. ``sort`` is ``updated`` (newest
    edit first, default), ``created`` (newest first) or ``name`` (A→Z).
    ``q`` matches against ``name`` or ``body_text`` (case-insensitive).
    ``is_active`` filters on the activation toggle — pickers pass
    ``True`` so operators never see an inactive template; the library
    page passes ``None`` so admins can review everything.
    ``display_status`` filters on the merged status the library's tabs
    use. ``ids`` limits the list to those templates (a batch read).
    Returns ``(rows, total)`` where each row is
    ``(MessageTemplate, whatsapp_extension)`` — a LEFT OUTER JOIN onto
    the WhatsApp extension so its Meta fields come back without an N+1
    fetch. Non-WA rows carry None.

    ``channel``, ``internal_status`` and ``display_status`` accept a
    single value or a list (OR-semantics)."""
    filters = {
        "org_id": org_id,
        "channel": channel,
        "internal_status": internal_status,
        "external_status": external_status,
        "is_active": is_active,
        "q": q,
        "display_status": display_status,
        "ids": ids,
    }
    total = (
        await session.execute(
            _apply_list_filters(select(func.count(MessageTemplate.id)), **filters)
        )
    ).scalar_one()

    # message_template_id is the reciprocal FK back to tbl_message_templates,
    # one-to-one for WA rows and NULL for every other channel. The org
    # equality keeps the join inside the tenant even without request context.
    listing = _apply_list_filters(
        select(MessageTemplate, WhatsAppTemplate).outerjoin(
            WhatsAppTemplate,
            and_(
                WhatsAppTemplate.message_template_id == MessageTemplate.id,
                WhatsAppTemplate.org_id == MessageTemplate.org_id,
            ),
        ),
        **filters,
    )

    order = {
        "name": (func.lower(MessageTemplate.name).asc(), MessageTemplate.id.asc()),
        "created": (MessageTemplate.created_at.desc(), MessageTemplate.id.desc()),
    }.get(sort, (MessageTemplate.updated_at.desc(), MessageTemplate.id.desc()))
    result = await session.execute(listing.order_by(*order).offset(offset).limit(limit))
    rows: list[tuple[MessageTemplate, WhatsAppTemplate | None]] = [
        (row[0], row[1]) for row in result.all()
    ]
    return rows, int(total)


async def latest_reviews_for_templates(
    session: AsyncSession,
    template_ids: list[uuid.UUID],
) -> dict[uuid.UUID, tuple[uuid.UUID | None, str, datetime, str | None]]:
    """Return ``{template_id: (reviewer_user_id, action, created_at, note)}``
    for every template in ``template_ids`` that has at least one review
    row. Latest = most recent ``created_at``.

    Powers the list / detail endpoints' ``last_reviewed_*`` fields so
    the SPA can render "Approved by X on Y" without an N+1 fetch per
    row. Templates with no review history are simply absent from the
    returned dict — the caller sets the three fields to ``None`` in
    that case."""
    if not template_ids:
        return {}
    # Window-function pick: rank rows per template_id by created_at DESC,
    # take rank=1. Single scan of the audit table with an index-supported
    # partition instead of N per-template ORDER BY LIMIT 1 subqueries.
    ranked = (
        select(
            MessageTemplateReview.template_id,
            MessageTemplateReview.reviewer_user_id,
            MessageTemplateReview.action,
            MessageTemplateReview.created_at,
            MessageTemplateReview.note,
            func.row_number()
            .over(
                partition_by=MessageTemplateReview.template_id,
                order_by=MessageTemplateReview.created_at.desc(),
            )
            .label("rn"),
        )
        .where(MessageTemplateReview.template_id.in_(template_ids))
        .subquery()
    )
    result = await session.execute(
        select(
            ranked.c.template_id,
            ranked.c.reviewer_user_id,
            ranked.c.action,
            ranked.c.created_at,
            ranked.c.note,
        ).where(ranked.c.rn == 1)
    )
    out: dict[uuid.UUID, tuple[uuid.UUID | None, str, datetime, str | None]] = {}
    for tpl_id, reviewer_id, action, created_at, note in result.all():
        # ``action`` comes back as the enum instance — .value for the
        # string wire representation the schema expects.
        out[tpl_id] = (reviewer_id, action.value, created_at, note)
    return out


async def count_templates_by_channel(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    include_archived: bool,
    display_status: TemplateDisplayStatus | list[TemplateDisplayStatus] | None = None,
    q: str | None = None,
) -> dict[str, int]:
    """``{channel: count}`` for the library's channel chips (one
    GROUP BY), through the same filter builder as :func:`list_templates`
    so each count equals that channel's list total for the same
    ``display_status`` + ``q``. Internal ``ai_prompt`` presets are never
    counted. Without ``display_status``, archived templates count only
    when ``include_archived``; with it, the statuses decide."""
    stmt = _apply_list_filters(
        select(MessageTemplate.channel, func.count()).group_by(MessageTemplate.channel),
        org_id=org_id,
        display_status=display_status,
        q=q,
    )
    if not display_status and not include_archived:
        stmt = stmt.where(MessageTemplate.internal_status != TemplateInternalStatus.archived)
    result = await session.execute(stmt)
    return {channel.value: int(n) for channel, n in result.all()}


# --- tbl_message_template_versions --------------------------------------


async def list_versions(
    session: AsyncSession,
    *,
    template_id: uuid.UUID,
    limit: int = 50,
    offset: int = 0,
) -> list[MessageTemplateVersion]:
    """All versions of ``template_id``, newest first."""
    rows = (
        (
            await session.execute(
                select(MessageTemplateVersion)
                .where(MessageTemplateVersion.template_id == template_id)
                .order_by(MessageTemplateVersion.version.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def get_version(
    session: AsyncSession,
    *,
    template_id: uuid.UUID,
    version: int,
) -> MessageTemplateVersion | None:
    """One specific past version. ``None`` if absent — the service
    raises :class:`TemplateNotFound` (no separate exception so clients
    can't distinguish "template missing" from "version missing")."""
    result = await session.execute(
        select(MessageTemplateVersion).where(
            MessageTemplateVersion.template_id == template_id,
            MessageTemplateVersion.version == version,
        )
    )
    return result.scalar_one_or_none()


# --- tbl_sms_dlt_templates ----------------------------------------------


async def get_dlt_metadata(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    template_id: uuid.UUID,
) -> SMSDLTTemplate | None:
    """Resolve the DLT extension row keyed on the central template
    id. ``None`` when the SMS template has never had DLT metadata
    captured (fresh draft)."""
    result = await session.execute(
        select(SMSDLTTemplate).where(
            SMSDLTTemplate.message_template_id == template_id,
            SMSDLTTemplate.org_id == org_id,
        )
    )
    return result.scalar_one_or_none()


async def find_by_dlt_template_id(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    dlt_template_id: str,
) -> SMSDLTTemplate | None:
    """Reverse lookup by the TRAI-issued template id. Used by future
    DLT status-sync paths to route an external status update to the
    matching central row."""
    result = await session.execute(
        select(SMSDLTTemplate).where(
            SMSDLTTemplate.org_id == org_id,
            SMSDLTTemplate.dlt_template_id == dlt_template_id,
        )
    )
    return result.scalar_one_or_none()


async def list_by_seed_keys(
    session: AsyncSession, *, org_id: uuid.UUID, seed_keys: list[str]
) -> list[MessageTemplate]:
    """The org's templates carrying any of ``seed_keys``."""
    result = await session.execute(
        select(MessageTemplate).where(
            MessageTemplate.org_id == org_id,
            MessageTemplate.seed_key.in_(seed_keys),
        )
    )
    return list(result.scalars().all())


async def list_by_names(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    channel: ConversationChannel,
    names: Sequence[str],
) -> list[MessageTemplate]:
    """The org's ``channel`` templates whose name is one of ``names``
    (case-insensitive, like the unique index)."""
    result = await session.execute(
        select(MessageTemplate).where(
            MessageTemplate.org_id == org_id,
            MessageTemplate.channel == channel,
            func.lower(MessageTemplate.name).in_([name.lower() for name in names]),
        )
    )
    return list(result.scalars().all())


async def list_names_lower(
    session: AsyncSession, *, org_id: uuid.UUID, channel: ConversationChannel
) -> set[str]:
    """Lower-cased names of the org's templates on ``channel`` (the
    unique index is on ``lower(name)`` per channel)."""
    result = await session.execute(
        select(func.lower(MessageTemplate.name)).where(
            MessageTemplate.org_id == org_id, MessageTemplate.channel == channel
        )
    )
    return set(result.scalars().all())


def add_template(session: AsyncSession, template: MessageTemplate) -> MessageTemplate:
    """Stage a new `tbl_message_templates` row in the unit-of-work."""
    session.add(template)
    return template


def add_template_version(
    session: AsyncSession, version: MessageTemplateVersion
) -> MessageTemplateVersion:
    """Stage a new `tbl_message_template_versions` row in the unit-of-work."""
    session.add(version)
    return version


def add_template_review(
    session: AsyncSession, review: MessageTemplateReview
) -> MessageTemplateReview:
    """Stage a new `tbl_message_template_reviews` row in the unit-of-work."""
    session.add(review)
    return review


__all__ = [
    "add_template",
    "add_template_review",
    "add_template_version",
    "find_by_dlt_template_id",
    "get_by_external_provider_id",
    "get_dlt_metadata",
    "get_template",
    "get_version",
    "list_by_names",
    "list_for_channel",
    "list_linked_for_update",
    "list_orgs_with_pending_whatsapp_templates",
    "list_pending_meta_template_ids",
    "list_templates",
    "list_versions",
]
