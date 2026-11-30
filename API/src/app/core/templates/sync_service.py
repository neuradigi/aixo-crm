"""External-status sync for the central template library
(``tasks/template-library`` Step 14; moved onto the shared Meta path by
templates-page-refresh Step 5).

* :func:`sync_external_status` — re-reads one WhatsApp template from Meta
  (``POST /templates/{id}/sync-external``).
* :func:`sync_all_pending` — re-reads every ``pending`` / ``paused``
  WhatsApp template in an org (the every-2-min Celery sweep, through
  :func:`sync_pending_for_all_orgs`).
* :func:`prepare_resubmit` — moves a rejected template back to draft.

Both syncs hand Meta's answer to
``integrations.whatsapp.template_sync_service.apply_meta_snapshot`` — the
same writes, guards and rejected / paused alerts as the status webhook —
and write no review row (a sync row used to replace "Approved by" in the
editor, and a paused template got one every 2 minutes). Meta failures
surface as :class:`MetaUnavailable`.

WA is the only channel with a real external review pipeline today; other
channels raise :class:`SyncNotSupported`.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.conversations.models import ConversationChannel
from src.app.core.integrations.crypto import decrypt
from src.app.core.integrations.whatsapp import data_access as wa_da
from src.app.core.integrations.whatsapp.connect import get_active_config
from src.app.core.integrations.whatsapp.exceptions import MetaUnavailable
from src.app.core.integrations.whatsapp.meta_graph_client import MetaGraphClient, MetaGraphError
from src.app.core.integrations.whatsapp.models import WhatsAppAccountConfig
from src.app.core.integrations.whatsapp.template_sync_service import (
    MetaTemplateItem,
    apply_meta_snapshot,
    finish_snapshot,
)
from src.app.core.templates import data_access as templates_da
from src.app.core.templates.exceptions import TemplateError
from src.app.core.templates.models import (
    MessageTemplate,
    MessageTemplateReview,
    TemplateExternalStatus,
    TemplateInternalStatus,
    TemplateReviewAction,
)
from src.app.shared.context import RequestContext, reset_context, set_context

logger = logging.getLogger(__name__)


class SyncNotSupported(TemplateError):
    """Raised when the channel has no external-provider sync today.
    Email / FB Messenger / IG Direct / push fall here; SMS-DLT will
    when an SMS provider ships."""

    def __init__(self, *, channel: str) -> None:
        super().__init__(f"the {channel!r} channel has no external status to sync")
        self.channel = channel


class MissingExtensionRow(TemplateError):
    """The WA extension row (or the connected WhatsApp account) a central
    WA template needs for a sync can't be found. Router maps to 409."""

    def __init__(self, *, channel: str, template_id: uuid.UUID) -> None:
        super().__init__(f"{channel} template {template_id} has no provider extension row")
        self.channel = channel
        self.template_id = template_id


async def sync_external_status(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    template_id: uuid.UUID,
    user_id: uuid.UUID | None,
    app_id: str,
    app_secret: str,
) -> MessageTemplate:
    """Re-read ``template_id`` from Meta — status, rejection reason,
    category and quality — and apply it through the shared Meta path.
    A template never submitted to Meta has nothing to read and comes
    back unchanged.

    Raises :class:`TemplateNotFound`, :class:`SyncNotSupported`,
    :class:`MissingExtensionRow`, :class:`MetaUnavailable`."""
    from src.app.core.templates.service import get_template

    template = await get_template(session, org_id=org_id, template_id=template_id)
    if template.channel != ConversationChannel.whatsapp:
        raise SyncNotSupported(channel=template.channel.value)

    wa_row = await wa_da.get_by_message_template_id(session, template.id, org_id=org_id)
    if wa_row is None:
        raise MissingExtensionRow(channel=template.channel.value, template_id=template.id)
    if not wa_row.meta_template_id:
        return template

    bundle = await get_active_config(session)
    if bundle is None or bundle[0].access_token_enc is None:
        raise MissingExtensionRow(channel=template.channel.value, template_id=template.id)
    integration, config = bundle

    observed_at = datetime.now(UTC)
    body = await _read_meta_template(
        _meta_client(config, app_id=app_id, app_secret=app_secret),
        token=decrypt(integration.access_token_enc),
        meta_template_id=wa_row.meta_template_id,
    )
    result = await apply_meta_snapshot(
        session,
        org_id=org_id,
        items=[MetaTemplateItem.from_graph(body)],
        observed_at=observed_at,
        integration_id=integration.id,
    )
    await session.commit()
    await finish_snapshot(result, actor_id=user_id)
    await session.refresh(template)
    return template


async def sync_all_pending(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    app_id: str,
    app_secret: str,
) -> dict[str, int]:
    """Re-read every ``pending`` / ``paused`` WhatsApp template in the org
    from Meta and apply the answers as one batch (two reads, one commit,
    one digest alert when several moved). A template Meta fails on is
    logged, counted in ``failed`` and skipped; the rest still apply.

    Returns ``{checked, updated, failed}`` for the Celery worker log."""
    meta_ids = await templates_da.list_pending_meta_template_ids(session, org_id=org_id)
    if not meta_ids:
        return {"checked": 0, "updated": 0, "failed": 0}
    bundle = await get_active_config(session)
    if bundle is None or bundle[0].access_token_enc is None:
        return {"checked": 0, "updated": 0, "failed": len(meta_ids)}
    integration, config = bundle
    client = _meta_client(config, app_id=app_id, app_secret=app_secret)
    token = decrypt(integration.access_token_enc)

    observed_at = datetime.now(UTC)
    items: list[MetaTemplateItem] = []
    failed = 0
    for meta_template_id in meta_ids:
        try:
            body = await _read_meta_template(client, token=token, meta_template_id=meta_template_id)
        except MetaUnavailable:
            failed += 1
            continue
        items.append(MetaTemplateItem.from_graph(body))

    result = await apply_meta_snapshot(
        session,
        org_id=org_id,
        items=items,
        observed_at=observed_at,
        integration_id=integration.id,
    )
    await session.commit()
    await finish_snapshot(result, actor_id=None)
    return {"checked": len(meta_ids), "updated": result.status_changed, "failed": failed}


async def sync_pending_for_all_orgs(*, app_id: str, app_secret: str) -> dict[str, int]:
    """The every-2-min sweep: :func:`sync_all_pending` for each org with a
    connected WhatsApp account and a template still pending / paused at
    Meta, each under that org's tenant context. One org's failure is
    logged and rolled back; the sweep carries on."""
    from src.app.shared.db import async_session

    totals = {"orgs": 0, "checked": 0, "updated": 0, "failed": 0}
    async with async_session() as session:
        org_ids = await templates_da.list_orgs_with_pending_whatsapp_templates(session)
        for org_id in org_ids:
            totals["orgs"] += 1
            token = set_context(RequestContext(org_id=org_id, user_id=None))
            try:
                result = await sync_all_pending(
                    session, org_id=org_id, app_id=app_id, app_secret=app_secret
                )
                for key in ("checked", "updated", "failed"):
                    totals[key] += result[key]
            except Exception:
                logger.exception("templates.sync sweep failed for org %s", org_id)
                totals["failed"] += 1
                await session.rollback()
            finally:
                reset_context(token)
    logger.info(
        "templates.sync sweep: orgs=%d checked=%d updated=%d failed=%d",
        totals["orgs"],
        totals["checked"],
        totals["updated"],
        totals["failed"],
    )
    return totals


def _meta_client(config: WhatsAppAccountConfig, *, app_id: str, app_secret: str) -> MetaGraphClient:
    return MetaGraphClient(api_version=config.api_version, app_id=app_id, app_secret=app_secret)


async def _read_meta_template(
    client: MetaGraphClient, *, token: str, meta_template_id: str
) -> dict[str, Any]:
    """One template's Graph object, with its id (Meta's node read doesn't
    echo it). Meta's error text goes to the log; callers get
    :class:`MetaUnavailable`."""
    try:
        body = await client.get_message_template(token=token, meta_template_id=meta_template_id)
    except MetaGraphError as exc:
        logger.warning(
            "templates.sync meta read failed template=%s status=%s code=%s: %s",
            meta_template_id,
            exc.http_status,
            exc.meta_code,
            exc.user_message,
        )
        raise MetaUnavailable(f"Meta read failed for template {meta_template_id}") from exc
    return {**body, "id": meta_template_id}


async def prepare_resubmit(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    template_id: uuid.UUID,
    user_id: uuid.UUID | None,
) -> MessageTemplate:
    """Step 14 — "Resubmit" affordance for templates Meta rejected.

    Flips the central row back to ``internal_status='draft'`` +
    ``external_status='n_a'`` so the operator can fix the body and
    submit again. Writes a review row of action=``external_sync``
    with a ``"resubmit prepared"`` note so the trail shows the
    operator-initiated reset.

    Only valid when the template's current ``external_status`` is
    ``rejected``. Other states raise :class:`TemplateError` and the
    router maps to 409 — protects against accidental clicks that
    would wipe a real provider verdict.

    Also clears the WhatsApp row's quality rating: it belongs to the
    rejected submission, not the one the operator is about to make."""
    from src.app.core.templates.service import get_template

    template = await get_template(session, org_id=org_id, template_id=template_id)

    if template.external_status != TemplateExternalStatus.rejected:
        raise TemplateError("resubmit is only available on rejected templates")

    template.internal_status = TemplateInternalStatus.draft
    template.external_status = TemplateExternalStatus.n_a
    wa_row = await wa_da.get_by_message_template_id(session, template.id, org_id=org_id)
    if wa_row is not None:
        wa_row.quality_score = None
        wa_row.quality_updated_at = None

    templates_da.add_template_review(
        session,
        MessageTemplateReview(
            org_id=org_id,
            template_id=template.id,
            version=template.current_version,
            reviewer_user_id=user_id,
            action=TemplateReviewAction.external_sync,
            note="resubmit prepared — operator cleared rejection",
        ),
    )
    await session.commit()
    await session.refresh(template)
    logger.info(
        "templates.resubmit_prepared org=%s template=%s",
        org_id,
        template.id,
    )
    return template


__all__ = [
    "MissingExtensionRow",
    "SyncNotSupported",
    "prepare_resubmit",
    "sync_all_pending",
    "sync_external_status",
    "sync_pending_for_all_orgs",
]
