"""Data-access layer for the custom-fields module.

Pure query helpers — no transactions, no audit, no source-rule
validations. Leaf module; never imports a ``service.py``.

Operations on the definitions table:

  * ``get_field_by_id`` — single-row read by PK, scoped to active tenant.
  * ``list_fields_query`` — definitions for one entity, optionally
    including hidden rows, ordered for stable form rendering.
  * ``lock_entity_definitions`` — transaction-scoped advisory lock that
    serializes name checks + writes for one org + entity.
  * ``insert_field`` / ``delete_field_row`` — caller commits; caller
    catches IntegrityError on the
    ``(org_id, entity_type, field_key)`` unique violation.
  * ``insert_retired_key`` / ``list_retired_keys`` — keys of deleted
    definitions, which key derivation treats as taken.

Per the architecture spec, ``custom_data`` JSONB column-level writes
(inside other entities' service files) stay where they are — those
are property mutations, not "queries".
"""

from __future__ import annotations

import uuid

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.custom_fields.models import CustomFieldDefinition, CustomFieldRetiredKey


async def get_field_by_id(
    session: AsyncSession, field_id: uuid.UUID
) -> CustomFieldDefinition | None:
    """Single-row read by PK. ``None`` on miss (or cross-tenant — the
    ORM filter applies)."""
    result = await session.execute(
        select(CustomFieldDefinition).where(CustomFieldDefinition.id == field_id)
    )
    return result.scalar_one_or_none()


async def list_fields_query(
    session: AsyncSession,
    *,
    entity_type: str,
    include_hidden: bool = False,
) -> list[CustomFieldDefinition]:
    """List definitions for one entity, ordered by display_order then
    field_key. Caller decides whether to include hidden rows."""
    stmt = select(CustomFieldDefinition).where(CustomFieldDefinition.entity_type == entity_type)
    if not include_hidden:
        stmt = stmt.where(CustomFieldDefinition.is_hidden.is_(False))
    stmt = stmt.order_by(
        CustomFieldDefinition.display_order,
        CustomFieldDefinition.field_key,
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def list_fields_by_entities(
    session: AsyncSession,
    *,
    entity_types: list[str],
    include_hidden: bool = False,
    org_id: uuid.UUID | None = None,
) -> list[CustomFieldDefinition]:
    """Batch read — pull every non-hidden definition for a set of
    entity types in a single SQL round-trip (the active tenant's, or
    ``org_id``'s when given).

    Backs the automation module's custom-field discovery
    (``tasks/automation-conditions/`` Step 6) — the ``/event-types``
    handler needs to append all definitions across every entity
    referenced by any event's ``custom_data`` mounts, and looping
    :func:`list_fields_query` per entity would be N+1.

    Ordering matches ``list_fields_query`` — display_order then
    field_key — so definitions render deterministically in the
    caller's dropdown across page reloads.
    """
    if not entity_types:
        return []
    stmt = select(CustomFieldDefinition).where(
        CustomFieldDefinition.entity_type.in_(entity_types),
    )
    if not include_hidden:
        stmt = stmt.where(CustomFieldDefinition.is_hidden.is_(False))
    if org_id is not None:
        stmt = stmt.where(CustomFieldDefinition.org_id == org_id)
    stmt = stmt.order_by(
        CustomFieldDefinition.entity_type,
        CustomFieldDefinition.display_order,
        CustomFieldDefinition.field_key,
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def lock_entity_definitions(
    session: AsyncSession, *, org_id: uuid.UUID, entity_type: str
) -> None:
    """Take a transaction-scoped advisory lock on one org + entity's
    definitions. Two concurrent creates / renames of the same name then
    run one after the other, so the second sees the first's row. Released
    when the caller commits or rolls back."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
        {"lock_key": f"custom_fields:{org_id}:{entity_type}"},
    )


def insert_field(session: AsyncSession, field: CustomFieldDefinition) -> None:
    """Register an already-constructed CustomFieldDefinition for INSERT."""
    session.add(field)


async def delete_field_row(session: AsyncSession, field: CustomFieldDefinition) -> None:
    """Mark a CustomFieldDefinition row for DELETE. Caller commits."""
    await session.delete(field)


async def insert_retired_key(
    session: AsyncSession, *, org_id: uuid.UUID, entity_type: str, field_key: str
) -> None:
    """Record a deleted definition's key. A key already retired (a pack
    re-created and deleted it again) is left as is. Caller commits."""
    await session.execute(
        pg_insert(CustomFieldRetiredKey)
        .values(org_id=org_id, entity_type=entity_type, field_key=field_key)
        .on_conflict_do_nothing(constraint="uq_custom_field_retired_keys_org_entity_key")
    )


async def list_retired_keys(
    session: AsyncSession, *, org_id: uuid.UUID, entity_type: str
) -> set[str]:
    """Every retired key on one org + entity."""
    result = await session.execute(
        select(CustomFieldRetiredKey.field_key).where(
            CustomFieldRetiredKey.org_id == org_id,
            CustomFieldRetiredKey.entity_type == entity_type,
        )
    )
    return set(result.scalars().all())


__all__ = [
    "delete_field_row",
    "get_field_by_id",
    "insert_field",
    "insert_retired_key",
    "list_fields_query",
    "list_retired_keys",
    "lock_entity_definitions",
]
