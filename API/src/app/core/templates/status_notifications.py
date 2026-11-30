"""Alerts for templates Meta rejected or paused (``tasks/template-library``
Step 14; digest added by templates-page-refresh Step 4).

Called after a commit by ``integrations.whatsapp.template_sync_service
.finish_snapshot`` — the one place every Meta status path (webhook,
per-template sync, sweeps, Sync Status button) ends — so they all send
the same alert. Kept apart from :mod:`.sync_service` because that module
drives the sync through ``template_sync_service``, which imports these.

Recipients for a template: its creator plus every user in the org holding
``templates.submit_external`` (Owners + Admins by default; custom roles
granted the key are picked up automatically).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Sequence

from src.app.core.permissions import data_access as permissions_da
from src.app.core.templates.models import MessageTemplate, TemplateExternalStatus

logger = logging.getLogger(__name__)

_ALERT_STATUSES = (TemplateExternalStatus.rejected, TemplateExternalStatus.paused)

# Template names listed in a digest body before "and N more".
_DIGEST_NAMES_SHOWN = 5


async def notify_external_status_change(
    *,
    org_id: uuid.UUID,
    template: MessageTemplate,
    new_status: TemplateExternalStatus,
    rejection_reason: str | None,
) -> None:
    """Fan a notification out to every recipient who should know that
    ``template`` was just rejected / paused by the provider.

    Best-effort — :func:`core.notifications.service.notify` is
    non-raising so a slow socket or missing preference row never
    fails the calling transaction."""
    if new_status not in _ALERT_STATUSES:
        return

    from src.app.core.notifications.service import notify

    recipients = await _resolve_notification_recipients(org_id, [template.created_by_user_id])
    if not recipients:
        return

    status_label = "rejected" if new_status == TemplateExternalStatus.rejected else "paused"
    title = f"Template '{template.name}' was {status_label} by Meta"
    body = rejection_reason or (
        "No reason supplied by Meta. Open the template to review + resubmit."
    )
    payload = {
        "template_id": str(template.id),
        "channel": template.channel.value,
        "external_status": new_status.value,
        "rejection_reason": rejection_reason,
    }

    for recipient_id in recipients:
        await notify(
            org_id=org_id,
            user_id=recipient_id,
            type="templates.external_status_changed",
            title=title,
            body=body,
            payload=payload,
        )

    logger.info(
        "templates.notify_external_status org=%s template=%s status=%s recipients=%d",
        org_id,
        template.id,
        new_status.value,
        len(recipients),
    )


async def notify_external_status_digest(
    *,
    org_id: uuid.UUID,
    changes: Sequence[tuple[MessageTemplate, TemplateExternalStatus]],
) -> None:
    """One notification per recipient when a single Meta sync moved
    several templates into rejected / paused — instead of one per
    template (50 rejections at once would otherwise be 50 × N alerts).

    Recipients are the union for every template in the batch. Same event
    type as the single-template alert, so the user's notification
    preferences apply unchanged."""
    changes = [(template, status) for template, status in changes if status in _ALERT_STATUSES]
    if not changes:
        return

    from src.app.core.notifications.service import notify

    recipients = await _resolve_notification_recipients(
        org_id, [template.created_by_user_id for template, _ in changes]
    )
    if not recipients:
        return

    rejected = sum(1 for _, s in changes if s == TemplateExternalStatus.rejected)
    paused = len(changes) - rejected
    counts = ", ".join(
        part
        for part in (
            f"{rejected} rejected" if rejected else "",
            f"{paused} paused" if paused else "",
        )
        if part
    )
    names = [template.name for template, _ in changes]
    shown = ", ".join(names[:_DIGEST_NAMES_SHOWN])
    if len(names) > _DIGEST_NAMES_SHOWN:
        shown += f" and {len(names) - _DIGEST_NAMES_SHOWN} more"
    title = f"{len(changes)} templates changed status at Meta ({counts})"
    body = f"{shown}. Open Templates to review and resubmit."
    payload = {
        "template_ids": [str(template.id) for template, _ in changes],
        "external_statuses": {str(template.id): status.value for template, status in changes},
    }

    for recipient_id in recipients:
        await notify(
            org_id=org_id,
            user_id=recipient_id,
            type="templates.external_status_changed",
            title=title,
            body=body,
            payload=payload,
        )
    logger.info(
        "templates.notify_external_status_digest org=%s templates=%d recipients=%d",
        org_id,
        len(changes),
        len(recipients),
    )


async def _resolve_notification_recipients(
    org_id: uuid.UUID, creator_ids: Iterable[uuid.UUID | None]
) -> list[uuid.UUID]:
    """The deduped legacy-UUID user ids to notify: the given template
    creators plus every ``templates.submit_external`` holder. Uses its own
    session so the call can happen post-commit without contending with
    the caller's transaction (mirroring ``audit.log`` /
    ``notifications.notify``)."""
    from src.app.shared.db import async_session

    recipient_set: set[uuid.UUID] = {c for c in creator_ids if c is not None}
    async with async_session() as session:
        holders = await permissions_da.list_user_ids_with_permission(
            session, org_id=org_id, permission_key="templates.submit_external"
        )
    recipient_set.update(holders)
    return list(recipient_set)


__all__ = ["notify_external_status_change", "notify_external_status_digest"]
