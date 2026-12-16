"""Data-access layer for the integrations module.

Pure query helpers — no transactions, no audit, no crypto, no
business rules. Leaf module; never imports a ``service.py``.

Operations grouped by entity:

  * Integrations (``tbl_integrations``)
      get_integration_for_provider, list_integrations,
      find_integration_for_org_provider,
      get_integration_by_webhook_secret_unscoped (raw SQL bypass for
      the public webhook entry point that has no JWT),
      insert_integration
  * Subscriptions (``tbl_integration_subscriptions``)
      get_subscription_by_id, list_subscriptions_query,
      find_subscription_for_form, get_integration_by_id (for the
      create-subscription parent existence check), insert_subscription,
      delete_subscription_row
  * DLQ (``tbl_integration_dlq``)
      get_dlq_by_id, list_dlq_query
"""

from __future__ import annotations

import uuid

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.integrations.meta.models import MetaPageToken
from src.app.core.integrations.models import (
    Integration,
    IntegrationDLQ,
    IntegrationProvider,
    IntegrationStatus,
    IntegrationSubscription,
)

# --- Integrations -------------------------------------------------------


async def get_integration_for_provider(
    session: AsyncSession, provider: IntegrationProvider
) -> Integration | None:
    """Single (active-tenant, provider) row, or ``None`` if the org
    has never connected this provider. Tenant scoping is automatic
    via the ORM filter on ``TenantScoped``."""
    return (
        await session.execute(select(Integration).where(Integration.provider == provider))
    ).scalar_one_or_none()


async def list_integrations(session: AsyncSession) -> list[Integration]:
    """Every integration row for the active tenant. Empty for orgs
    that haven't connected anything yet."""
    rows = (
        (await session.execute(select(Integration).order_by(Integration.provider))).scalars().all()
    )
    return list(rows)


async def find_integration_for_org_provider(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    provider: IntegrationProvider,
) -> Integration | None:
    """Upsert pre-read — locate the existing row by the
    ``(org_id, provider)`` composite so the service decides between
    INSERT and in-place UPDATE."""
    return (
        await session.execute(
            select(Integration)
            .where(Integration.org_id == org_id)
            .where(Integration.provider == provider)
        )
    ).scalar_one_or_none()


async def get_integration_by_id(
    session: AsyncSession, integration_id: uuid.UUID
) -> Integration | None:
    """Single-row read by PK. Used by the create-subscription parent
    existence check."""
    return (
        await session.execute(select(Integration).where(Integration.id == integration_id))
    ).scalar_one_or_none()


async def get_integration_by_webhook_secret_unscoped(
    session: AsyncSession, *, webhook_secret: str
) -> Integration | None:
    """Load an integration BYPASSING the tenant filter, keyed by its
    ``webhook_secret``. Public webhook entry point has no JWT and
    needs to learn the org from the row itself.

    Uses raw SQL to defeat the ``do_orm_execute`` auto-filter. Safe
    by design: ``webhook_secret`` is UNIQUE (migration 0049) so the
    predicate selects at most one row, and the secret IS the
    authentication factor.
    """
    if not webhook_secret:
        return None
    sql = text(
        """
        SELECT id, org_id, provider, status, account_id, account_label,
               access_token_enc, refresh_token_enc, token_expires_at,
               scopes, last_error, connected_at, connected_by,
               disconnected_at, disconnected_by, updated_at,
               webhook_secret
        FROM tbl_integrations
        WHERE webhook_secret = :secret
        LIMIT 1
        """
    )
    row = (await session.execute(sql, {"secret": webhook_secret})).mappings().first()
    if row is None:
        return None
    return Integration(
        id=row["id"],
        org_id=row["org_id"],
        provider=IntegrationProvider(row["provider"]),
        status=IntegrationStatus(row["status"]),
        account_id=row["account_id"],
        account_label=row["account_label"],
        access_token_enc=row["access_token_enc"],
        refresh_token_enc=row["refresh_token_enc"],
        token_expires_at=row["token_expires_at"],
        scopes=row["scopes"],
        last_error=row["last_error"],
        connected_at=row["connected_at"],
        connected_by=row["connected_by"],
        disconnected_at=row["disconnected_at"],
        disconnected_by=row["disconnected_by"],
        updated_at=row["updated_at"],
        webhook_secret=row["webhook_secret"],
    )


async def find_meta_form_route_unscoped(
    session: AsyncSession, *, form_id: str
) -> tuple[uuid.UUID, uuid.UUID, IntegrationStatus] | None:
    """``(org_id, integration_id, integration status)`` of the Meta Ads
    integration that has lead form ``form_id`` attached, BYPASSING the
    tenant filter — the lead worker uses it to find the org of a
    delivery whose Page has no saved token. Raw SQL to defeat the
    ``do_orm_execute`` auto-filter; ``form_id`` comes from a delivery
    the webhook already authenticated."""
    if not form_id:
        return None
    sql = text(
        """
        SELECT s.org_id, s.integration_id, i.status
        FROM tbl_integration_subscriptions s
        JOIN tbl_integrations i ON i.id = s.integration_id
        WHERE s.external_form_id = :form_id
          AND i.provider = 'meta_ads'
        ORDER BY s.created_at DESC
        LIMIT 1
        """
    )
    row = (await session.execute(sql, {"form_id": form_id})).mappings().first()
    if row is None:
        return None
    return row["org_id"], row["integration_id"], IntegrationStatus(row["status"])


async def list_meta_page_tokens(
    session: AsyncSession, *, integration_id: uuid.UUID
) -> list[MetaPageToken]:
    """Every Page token saved for a Meta Ads integration (one per
    subscribed Page)."""
    result = await session.execute(
        select(MetaPageToken).where(MetaPageToken.integration_id == integration_id)
    )
    return list(result.scalars().all())


async def delete_meta_page_tokens(session: AsyncSession, *, integration_id: uuid.UUID) -> None:
    """Stage the deletion of every Page token saved for the integration."""
    await session.execute(
        delete(MetaPageToken).where(MetaPageToken.integration_id == integration_id)
    )


def insert_integration(session: AsyncSession, integration: Integration) -> None:
    """Register an already-constructed Integration for INSERT."""
    session.add(integration)


# --- Subscriptions ------------------------------------------------------


async def get_subscription_by_id(
    session: AsyncSession, subscription_id: uuid.UUID
) -> IntegrationSubscription | None:
    """Single-row read by PK."""
    return (
        await session.execute(
            select(IntegrationSubscription).where(IntegrationSubscription.id == subscription_id)
        )
    ).scalar_one_or_none()


async def list_subscriptions_query(
    session: AsyncSession,
    *,
    integration_id: uuid.UUID | None = None,
) -> list[IntegrationSubscription]:
    """All subscriptions in the active tenant, optionally filtered to
    one integration. Tenant scope is automatic via the ORM filter."""
    stmt = select(IntegrationSubscription).order_by(IntegrationSubscription.created_at.desc())
    if integration_id is not None:
        stmt = stmt.where(IntegrationSubscription.integration_id == integration_id)
    rows = (await session.execute(stmt)).scalars().all()
    return list(rows)


async def find_subscription_for_form(
    session: AsyncSession,
    *,
    integration_id: uuid.UUID,
    external_form_id: str,
) -> IntegrationSubscription | None:
    """Webhook worker lookup — locate the subscription that matches
    one inbound payload's ``(integration_id, external_form_id)`` pair.
    Returns ``None`` when no subscription matches (worker DLQs the
    delivery with ``no_subscription``)."""
    return (
        await session.execute(
            select(IntegrationSubscription)
            .where(IntegrationSubscription.integration_id == integration_id)
            .where(IntegrationSubscription.external_form_id == external_form_id)
        )
    ).scalar_one_or_none()


def insert_subscription(session: AsyncSession, subscription: IntegrationSubscription) -> None:
    """Register an already-constructed IntegrationSubscription for
    INSERT."""
    session.add(subscription)


async def list_subscription_form_ids(
    session: AsyncSession,
    *,
    integration_id: uuid.UUID,
) -> set[str]:
    """Return the set of ``external_form_id`` strings already subscribed
    for the given integration. Used by the Step-13 auto-attach helper
    for an O(1) skip-check when a Page is re-subscribed — cheaper than
    per-form ``find_subscription_for_form`` round-trips."""
    rows = (
        await session.execute(
            select(IntegrationSubscription.external_form_id).where(
                IntegrationSubscription.integration_id == integration_id
            )
        )
    ).scalars().all()
    return set(rows)


async def delete_subscription_row(
    session: AsyncSession, subscription: IntegrationSubscription
) -> None:
    """Mark an IntegrationSubscription row for DELETE. Caller commits."""
    await session.delete(subscription)


# --- DLQ ----------------------------------------------------------------


async def get_dlq_by_id(session: AsyncSession, dlq_id: uuid.UUID) -> IntegrationDLQ | None:
    """Single-row DLQ read by PK. Used by the replay endpoint before
    it re-enqueues."""
    return (
        await session.execute(select(IntegrationDLQ).where(IntegrationDLQ.id == dlq_id))
    ).scalar_one_or_none()


async def list_dlq_query(
    session: AsyncSession,
    *,
    page: int = 1,
    size: int = 50,
    provider: IntegrationProvider | None = None,
    include_replayed: bool = True,
) -> tuple[list[IntegrationDLQ], int]:
    """Paginated DLQ list for the active tenant. ``include_replayed=
    False`` excludes rows that have been replayed OR discarded —
    drives the status panel's "X failed in last 24h" counter without
    double-counting addressed rows."""
    filters = []
    if provider is not None:
        filters.append(IntegrationDLQ.provider == provider)
    if not include_replayed:
        filters.append(IntegrationDLQ.replayed_at.is_(None))

    base = select(IntegrationDLQ).where(*filters).order_by(IntegrationDLQ.created_at.desc())
    count_stmt = select(func.count()).select_from(IntegrationDLQ).where(*filters)
    total = (await session.execute(count_stmt)).scalar_one()
    rows = (await session.execute(base.offset((page - 1) * size).limit(size))).scalars().all()
    return list(rows), total


__all__ = [
    "delete_meta_page_tokens",
    "delete_subscription_row",
    "find_integration_for_org_provider",
    "find_meta_form_route_unscoped",
    "find_subscription_for_form",
    "get_dlq_by_id",
    "get_integration_by_id",
    "get_integration_by_webhook_secret_unscoped",
    "get_integration_for_provider",
    "get_subscription_by_id",
    "insert_integration",
    "insert_subscription",
    "list_dlq_query",
    "list_meta_page_tokens",
    "list_integrations",
    "list_subscriptions_query",
]
