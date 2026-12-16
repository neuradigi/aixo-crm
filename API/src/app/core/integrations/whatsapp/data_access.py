"""Data-access layer for the WhatsApp integration module.

Pure query helpers — no transactions, no audit. Leaf module; never
imports a `service.py`.

Three lookups against ``tbl_whatsapp_templates``: by own PK, by central
template UUID (Step-9 reverse-lookup so a central template finds its
Meta-specific extension row), and by Meta's template id (Step-8
webhook routing for ``status_update`` events).

Tenant scoping comes from the global ``do_orm_execute`` listener
(WhatsAppTemplate is TenantScoped); callers must have
``RequestContext.org_id`` set. ``list_live_claims_for_waba`` (WABA
ownership + webhook routing) and ``list_connected_org_ids`` (the hourly
refresh's worklist) are the deliberate cross-tenant reads; both return ids
only.
"""

from __future__ import annotations

import uuid

from sqlalchemy import or_, select, tuple_
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.integrations.whatsapp.models import WhatsAppBlockListEntry, WhatsAppTemplate


async def list_live_claims_for_waba(
    session: AsyncSession, *, waba_id: str
) -> list[tuple[uuid.UUID, str]]:
    """Every ``(org_id, phone_id)`` holding ``waba_id`` on a live
    (not disconnected) integration, newest connection first.

    Reads across tenants on purpose: connect uses it to refuse a WABA
    another org already holds, and webhook routing uses it before any
    tenant context exists. Raw SQL keeps the ORM tenant filter out, the
    same approach as ``connect.find_org_by_phone_id``. Returns ids only,
    never credentials."""
    result = await session.execute(
        sql_text(
            """
            SELECT c.org_id, c.phone_id
            FROM tbl_whatsapp_account_configs c
            JOIN tbl_integrations i ON i.id = c.integration_id
            WHERE c.waba_id = :waba_id
              AND i.disconnected_at IS NULL
            ORDER BY i.connected_at DESC NULLS LAST
            """
        ),
        {"waba_id": waba_id},
    )
    return [(row.org_id, row.phone_id) for row in result]


async def list_connected_org_ids(session: AsyncSession) -> list[uuid.UUID]:
    """Orgs with a connected WhatsApp integration holding a token — the
    hourly template refresh's worklist. Cross-tenant on purpose (Celery
    beat has no tenant context); raw SQL keeps the ORM tenant filter
    out. Returns ids only."""
    result = await session.execute(
        sql_text(
            """
            SELECT DISTINCT org_id
            FROM tbl_integrations
            WHERE provider = 'whatsapp'
              AND status = 'connected'
              AND access_token_enc IS NOT NULL
            """
        )
    )
    return [row.org_id for row in result]


async def get_by_id(session: AsyncSession, template_id: uuid.UUID) -> WhatsAppTemplate | None:
    """Resolve a WA template by its own UUID PK."""
    result = await session.execute(
        select(WhatsAppTemplate).where(WhatsAppTemplate.id == template_id)
    )
    return result.scalar_one_or_none()


async def get_by_message_template_id(
    session: AsyncSession,
    message_template_id: uuid.UUID,
    *,
    org_id: uuid.UUID | None = None,
) -> WhatsAppTemplate | None:
    """Reverse lookup — given the central row's UUID, return the
    WA extension row (if any). Used by the Step-9 external-submission
    dispatcher when the central row was created via the new editor and
    needs its Meta-specific sidecar. ``org_id`` adds an explicit tenant
    filter for callers outside a request (the auto-send sweep)."""
    stmt = select(WhatsAppTemplate).where(
        WhatsAppTemplate.message_template_id == message_template_id
    )
    if org_id is not None:
        stmt = stmt.where(WhatsAppTemplate.org_id == org_id)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_by_meta_template_id(
    session: AsyncSession, meta_template_id: str
) -> WhatsAppTemplate | None:
    """Webhook reverse lookup — given Meta's template id, return the
    WA extension row. ``status_update`` webhooks (Step 8 of
    ``whatsapp-platform-upgrade``) call into this to route the
    update."""
    result = await session.execute(
        select(WhatsAppTemplate).where(WhatsAppTemplate.meta_template_id == meta_template_id)
    )
    return result.scalar_one_or_none()


async def get_by_integration_name_lang(
    session: AsyncSession,
    *,
    integration_id: uuid.UUID,
    name: str,
    language: str,
) -> WhatsAppTemplate | None:
    """Lookup by the natural key that backs
    ``uq_whatsapp_templates_integration_name_lang``. Used by
    ``ensure_wa_extension_row`` to adopt an existing orphan row (Meta
    sync creates rows with ``message_template_id=NULL``) instead of
    tripping the unique constraint on an INSERT."""
    result = await session.execute(
        select(WhatsAppTemplate).where(
            WhatsAppTemplate.integration_id == integration_id,
            WhatsAppTemplate.name == name,
            WhatsAppTemplate.language == language,
        )
    )
    return result.scalar_one_or_none()


async def list_templates_for_update(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    meta_template_ids: set[str],
    name_language_keys: set[tuple[str, str]],
    integration_id: uuid.UUID | None = None,
) -> list[WhatsAppTemplate]:
    """Every WA row in ``org_id`` matching any of Meta's template ids or
    ``(name, language)`` keys — one read for a whole batch of Meta data —
    locked ``FOR UPDATE`` in id order. The lock makes concurrent writers
    (webhook, sweep, Sync button) take turns on a row, so each one's
    freshness check sees the other's committed values; id order keeps
    two batches from deadlocking. ``integration_id`` narrows the key
    match to one WhatsApp account when the caller knows it."""
    if not meta_template_ids and not name_language_keys:
        return []
    matches = []
    if meta_template_ids:
        matches.append(WhatsAppTemplate.meta_template_id.in_(meta_template_ids))
    if name_language_keys:
        matches.append(
            tuple_(WhatsAppTemplate.name, WhatsAppTemplate.language).in_(name_language_keys)
        )
    stmt = select(WhatsAppTemplate).where(WhatsAppTemplate.org_id == org_id, or_(*matches))
    if integration_id is not None:
        stmt = stmt.where(WhatsAppTemplate.integration_id == integration_id)
    result = await session.execute(stmt.order_by(WhatsAppTemplate.id).with_for_update())
    return list(result.scalars().all())


async def list_templates_for_integration(
    session: AsyncSession, *, org_id: uuid.UUID, integration_id: uuid.UUID
) -> list[WhatsAppTemplate]:
    """Every WA row of one WhatsApp account — the full sync's working set —
    locked ``FOR UPDATE`` in id order (same reasoning as
    :func:`list_templates_for_update`)."""
    result = await session.execute(
        select(WhatsAppTemplate)
        .where(
            WhatsAppTemplate.org_id == org_id,
            WhatsAppTemplate.integration_id == integration_id,
        )
        .order_by(WhatsAppTemplate.id)
        .with_for_update()
    )
    return list(result.scalars().all())


def add_template(session: AsyncSession, row: WhatsAppTemplate) -> WhatsAppTemplate:
    """Stage a new WA row in the unit of work."""
    session.add(row)
    return row


async def delete_template(session: AsyncSession, row: WhatsAppTemplate) -> None:
    """Stage a WA row's deletion in the unit of work."""
    await session.delete(row)


async def list_blocked_numbers(
    session: AsyncSession, *, org_id: uuid.UUID, phone_numbers: list[str]
) -> set[str]:
    """Which of ``phone_numbers`` (digits only, as the block list stores
    them) are on the org's block list — one query for a whole audience."""
    if not phone_numbers:
        return set()
    rows = await session.execute(
        select(WhatsAppBlockListEntry.phone_number).where(
            WhatsAppBlockListEntry.org_id == org_id,
            WhatsAppBlockListEntry.phone_number.in_(phone_numbers),
        )
    )
    return set(rows.scalars().all())


__all__ = [
    "add_template",
    "delete_template",
    "get_by_id",
    "get_by_integration_name_lang",
    "get_by_message_template_id",
    "get_by_meta_template_id",
    "list_blocked_numbers",
    "list_connected_org_ids",
    "list_live_claims_for_waba",
    "list_templates_for_integration",
    "list_templates_for_update",
]
