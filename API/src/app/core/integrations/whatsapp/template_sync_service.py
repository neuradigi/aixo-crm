"""One path from Meta's view of WhatsApp templates to our rows.

templates-page-refresh Step 4. Every writer of what Meta says about a
template hands Meta's template data to :func:`apply_meta_snapshot`, commits,
then calls :func:`finish_snapshot` — so they all write the same fields the
same way:

* Meta status → WA ``status`` / ``submission_status`` / ``rejection_reason``
  and the central ``external_status`` (one map, :mod:`.constants`).
* Meta category → WA ``category``, and — only when Meta re-categorises — the
  central send-guard ``category``.
* Meta quality → ``quality_score`` / ``quality_updated_at`` (newer wins).

Guards: the rows are read ``FOR UPDATE``, so concurrent writers take turns,
and an observation older than a row's ``last_synced_at`` changes no status.
Archived templates get WA data only (no status change, no alert). A linked
template at ``n_a`` (reset for resubmit) stays ``n_a``. Nothing writes a
review row — that would hide "Approved by" in the editor; attribution goes
to the audit event :func:`finish_snapshot` writes.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core import audit
from src.app.core.integrations.whatsapp import data_access as wa_da
from src.app.core.integrations.whatsapp.constants import (
    META_CATEGORY_TO_LIBRARY,
    META_TEMPLATE_STATUS,
    TEMPLATE_QUALITY_SCORES,
)
from src.app.core.integrations.whatsapp.models import (
    WhatsAppTemplate,
    WhatsAppTemplateSubmissionStatus,
)
from src.app.core.templates import data_access as templates_da
from src.app.core.templates.models import (
    MessageTemplate,
    TemplateExternalStatus,
    TemplateInternalStatus,
)
from src.app.core.templates.status_notifications import (
    notify_external_status_change,
    notify_external_status_digest,
)

logger = logging.getLogger(__name__)

_ALERT_STATUSES = (TemplateExternalStatus.rejected, TemplateExternalStatus.paused)


def _text(value: Any) -> str | None:
    return None if value is None or value == "" else str(value)


@dataclass(frozen=True)
class MetaTemplateItem:
    """What Meta says about one template, from a webhook event or a Graph
    template object (:meth:`from_graph`). A ``None`` field means Meta said
    nothing about it this time; the stored value is kept."""

    meta_template_id: str | None
    name: str | None = None
    language: str | None = None
    status: str | None = None
    rejected_reason: str | None = None
    category: str | None = None
    quality_score: str | None = None
    quality_at: datetime | None = None

    @classmethod
    def from_graph(cls, obj: dict[str, Any]) -> MetaTemplateItem:
        """Parse one Graph template object (``GET /{template_id}`` or an
        element of ``/{waba_id}/message_templates``). ``quality_score`` is an
        object — ``{"score": "GREEN", "date": <unix seconds>}``; Meta sends
        ``rejected_reason`` as the string ``"NONE"`` when there is none."""
        quality = obj.get("quality_score")
        score = quality.get("score") if isinstance(quality, dict) else None
        measured = quality.get("date") if isinstance(quality, dict) else None
        reason = _text(obj.get("rejected_reason"))
        return cls(
            meta_template_id=_text(obj.get("id")),
            name=_text(obj.get("name")),
            language=_text(obj.get("language")),
            status=_text(obj.get("status")),
            rejected_reason=None if reason == "NONE" else reason,
            category=_text(obj.get("category")),
            quality_score=_text(score),
            quality_at=(
                datetime.fromtimestamp(measured, UTC) if isinstance(measured, int | float) else None
            ),
        )


@dataclass
class SnapshotResult:
    """What one :func:`apply_meta_snapshot` call changed. ``alerts`` are the
    central rows Meta moved into rejected / paused — sent by
    :func:`finish_snapshot` after the caller's commit; ``approved`` the
    central rows Meta just approved (their waiting presets turn on)."""

    org_id: uuid.UUID
    checked: int = 0
    unmatched: int = 0
    applied: int = 0
    status_changed: int = 0
    quality_changed: int = 0
    alerts: list[tuple[MessageTemplate, TemplateExternalStatus, str | None]] = field(
        default_factory=list
    )
    approved: list[uuid.UUID] = field(default_factory=list)
    changes: list[dict[str, str]] = field(default_factory=list)


async def apply_meta_snapshot(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    items: Sequence[MetaTemplateItem],
    observed_at: datetime,
    integration_id: uuid.UUID | None = None,
) -> SnapshotResult:
    """Apply Meta's data for any number of templates to this org's rows.

    Two reads for the whole batch — the WA rows (by Meta id or
    ``(name, language)``, narrowed to ``integration_id`` when given) and
    their linked central rows — then in-memory writes. ``observed_at`` is
    when Meta's data was read. Does **not** commit: the caller commits once,
    then calls :func:`finish_snapshot`."""
    result = SnapshotResult(org_id=org_id, checked=len(items))
    wa_rows = await wa_da.list_templates_for_update(
        session,
        org_id=org_id,
        meta_template_ids={i.meta_template_id for i in items if i.meta_template_id},
        name_language_keys={(i.name, i.language) for i in items if i.name and i.language},
        integration_id=integration_id,
    )
    by_meta_id = {row.meta_template_id: row for row in wa_rows if row.meta_template_id}
    by_key = {(row.name, row.language): row for row in wa_rows}

    matched: list[tuple[MetaTemplateItem, WhatsAppTemplate]] = []
    for item in items:
        row = by_meta_id.get(item.meta_template_id) if item.meta_template_id else None
        if row is None and item.name and item.language:
            row = by_key.get((item.name, item.language))
        if row is None:
            result.unmatched += 1
            continue
        matched.append((item, row))

    centrals = await templates_da.list_linked_for_update(
        session,
        org_id=org_id,
        template_ids={row.message_template_id for _, row in matched if row.message_template_id},
        external_provider_ids={row.meta_template_id for _, row in matched if row.meta_template_id},
    )
    central_by_id = {c.id: c for c in centrals}
    central_by_provider_id = {c.external_provider_id: c for c in centrals if c.external_provider_id}

    for item, row in matched:
        central = central_by_id.get(row.message_template_id) or central_by_provider_id.get(
            row.meta_template_id
        )
        if _apply_item(result, item, row, central, observed_at):
            result.applied += 1
    return result


def _apply_item(
    result: SnapshotResult,
    item: MetaTemplateItem,
    row: WhatsAppTemplate,
    central: MessageTemplate | None,
    observed_at: datetime,
) -> bool:
    """Apply one item; True when anything was written."""
    live_central = (
        central
        if central is not None and central.internal_status != TemplateInternalStatus.archived
        else None
    )
    wrote = False
    if item.status is not None:
        wrote |= _apply_status(result, item, row, live_central, observed_at)
    if item.category is not None:
        wrote |= _apply_category(item, row, live_central)
    if item.quality_score is not None:
        wrote |= _apply_quality(result, item, row, observed_at)
    return wrote


def _apply_status(
    result: SnapshotResult,
    item: MetaTemplateItem,
    row: WhatsAppTemplate,
    central: MessageTemplate | None,
    observed_at: datetime,
) -> bool:
    meta_status = (item.status or "").upper()
    mapped = META_TEMPLATE_STATUS.get(meta_status)
    if mapped is None:
        logger.warning("whatsapp template %s: unknown Meta status %r", row.id, item.status)
        return False
    if row.last_synced_at is not None and row.last_synced_at > observed_at:
        # A newer observation already landed on this row.
        return False
    submission_status, central_status = mapped

    before = row.submission_status
    row.submission_status = submission_status
    row.status = meta_status
    if submission_status == WhatsAppTemplateSubmissionStatus.rejected:
        row.rejection_reason = item.rejected_reason or row.rejection_reason
    elif submission_status == WhatsAppTemplateSubmissionStatus.approved:
        row.rejection_reason = None
    if item.meta_template_id and not row.meta_template_id:
        # Backfill — Meta sent an id we never recorded (e.g. the submit
        # response was lost in transit).
        row.meta_template_id = item.meta_template_id
    row.last_synced_at = observed_at
    if before != submission_status:
        result.changes.append(
            {
                "whatsapp_template_id": str(row.id),
                "before": before.value,
                "after": submission_status.value,
                "meta_status": meta_status,
            }
        )

    if (
        central is not None
        and central.external_status != TemplateExternalStatus.n_a
        and central.external_status != central_status
    ):
        central.external_status = central_status
        result.status_changed += 1
        if central_status in _ALERT_STATUSES:
            result.alerts.append((central, central_status, row.rejection_reason))
        elif central_status == TemplateExternalStatus.approved:
            result.approved.append(central.id)
    return True


def _apply_category(
    item: MetaTemplateItem, row: WhatsAppTemplate, central: MessageTemplate | None
) -> bool:
    """Only a re-categorisation by Meta moves the central send-guard
    category; the operator's own choice stands until Meta changes its mind."""
    meta_category = (item.category or "").upper()
    if (row.category or "").upper() == meta_category:
        return False
    row.category = meta_category
    library_category = META_CATEGORY_TO_LIBRARY.get(meta_category)
    if central is not None and library_category is not None:
        central.category = library_category
    return True


def _apply_quality(
    result: SnapshotResult,
    item: MetaTemplateItem,
    row: WhatsAppTemplate,
    observed_at: datetime,
) -> bool:
    score = (item.quality_score or "").upper()
    if score not in TEMPLATE_QUALITY_SCORES:
        logger.warning("whatsapp template %s: unknown quality score %r", row.id, item.quality_score)
        return False
    measured_at = item.quality_at or observed_at
    if row.quality_updated_at is not None and measured_at <= row.quality_updated_at:
        return False
    if row.quality_score != score:
        result.quality_changed += 1
    row.quality_score = score
    row.quality_updated_at = measured_at
    return True


async def finish_snapshot(result: SnapshotResult, *, actor_id: uuid.UUID | None) -> None:
    """After the caller's commit: the rejected / paused alert — one per
    template, or a single digest when the batch moved several — the
    preset workflows waiting on a newly approved template turned on, then
    one audit event carrying the actor and what changed. Never called
    when the commit failed, so nothing is announced that didn't land."""
    if len(result.alerts) == 1:
        template, status, reason = result.alerts[0]
        await notify_external_status_change(
            org_id=result.org_id, template=template, new_status=status, rejection_reason=reason
        )
    elif result.alerts:
        await notify_external_status_digest(
            org_id=result.org_id,
            changes=[(template, status) for template, status, _ in result.alerts],
        )

    if result.approved:
        from src.app.core.workflows.service import activate_presets_for_approved_templates

        await activate_presets_for_approved_templates(
            org_id=result.org_id, template_ids=result.approved
        )

    if result.applied:
        await audit.log(
            "integration.whatsapp.templates_meta_applied",
            entity_type="whatsapp_template",
            org_id=result.org_id,
            user_id=actor_id,
            after={
                "checked": result.checked,
                "applied": result.applied,
                "unmatched": result.unmatched,
                "status_changed": result.status_changed,
                "quality_changed": result.quality_changed,
                "changes": result.changes,
            },
        )


__all__ = [
    "MetaTemplateItem",
    "SnapshotResult",
    "apply_meta_snapshot",
    "finish_snapshot",
]
