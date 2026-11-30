"""WhatsApp Business Account webhooks — one dispatcher
(templates-page-refresh Step 6).

Meta posts account-level changes to the same callback URL as messages:
``{"object": "whatsapp_business_account", "entry": [...]}``, one ``entry``
per WABA (``entry.id`` = WABA id, ``entry.time`` = unix seconds), each with
any number of ``changes`` named by ``field``. This module handles the three
account fields we act on:

* ``message_template_status_update`` and ``message_template_quality_update``
  → ``template_sync_service.apply_meta_snapshot`` (the shared Meta path);
* ``phone_number_quality_update`` → ``health_service.apply_webhook_quality_event``.

Order of trust: with a platform app secret the signature is checked
**before anything is read**; with per-org secrets each entry is routed to
its org and checked against that org's secret, and an entry that fails is
skipped. Every entry is applied in its own org's context — a payload mixing
WABAs never writes one org's data into another. At most
``_MAX_CHANGES_PER_PAYLOAD`` changes are processed. Unknown WABAs,
templates and fields are skipped and logged by id only.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.conversations.adapters.whatsapp import verify_meta_signature
from src.app.core.integrations.crypto import decrypt
from src.app.core.integrations.whatsapp.connect import find_org_by_waba_id
from src.app.core.integrations.whatsapp.health_service import apply_webhook_quality_event
from src.app.core.integrations.whatsapp.models import WhatsAppAccountConfig
from src.app.core.integrations.whatsapp.template_sync_service import (
    MetaTemplateItem,
    apply_meta_snapshot,
    finish_snapshot,
)
from src.app.shared.context import RequestContext, reset_context, set_context

logger = logging.getLogger(__name__)

TEMPLATE_STATUS_FIELD = "message_template_status_update"
TEMPLATE_QUALITY_FIELD = "message_template_quality_update"
PHONE_QUALITY_FIELD = "phone_number_quality_update"
ACCOUNT_FIELDS = frozenset({TEMPLATE_STATUS_FIELD, TEMPLATE_QUALITY_FIELD, PHONE_QUALITY_FIELD})

# Bounds the work one signed request can ask for.
_MAX_CHANGES_PER_PAYLOAD = 1000


class InvalidWebhookSignature(Exception):
    """The ``X-Hub-Signature-256`` header doesn't match the body. The
    router answers 403."""


@dataclass(frozen=True)
class PhoneQualityEvent:
    """A parsed ``phone_number_quality_update`` change."""

    quality: str
    current_limit: str | None
    occurred_at: datetime | None


def is_account_webhook(payload: dict[str, Any]) -> bool:
    """True when any change in the payload carries an account-level field
    this module handles (as opposed to a messages / statuses payload)."""
    return any(change.get("field") in ACCOUNT_FIELDS for _, change in _changes(payload))


async def handle_account_webhook(
    session: AsyncSession,
    *,
    raw_body: bytes,
    signature: str | None,
    payload: dict[str, Any],
    platform_secret: str,
) -> dict[str, int]:
    """Verify, route and apply every account-level change in ``payload``.

    Returns ``{entries, applied, skipped}``. Raises
    :class:`InvalidWebhookSignature` when the platform secret rejects the
    body, or — with per-org secrets — when no routed entry's secret
    accepts it."""
    if platform_secret and not verify_meta_signature(raw_body, signature, platform_secret):
        raise InvalidWebhookSignature

    counts = {"entries": 0, "applied": 0, "skipped": 0}
    budget = _MAX_CHANGES_PER_PAYLOAD
    rejected_entries = 0
    for entry in _entries(payload):
        changes = [c for c in _entry_changes(entry) if c.get("field") in ACCOUNT_FIELDS]
        changes, overflow = changes[:budget], changes[budget:]
        counts["skipped"] += len(overflow)
        if not changes:
            continue
        budget -= len(changes)

        waba_id = str(entry.get("id") or "")
        bundle = await find_org_by_waba_id(session, waba_id=waba_id)
        if bundle is None:
            logger.info("whatsapp account webhook: no org for waba %s", waba_id)
            counts["skipped"] += len(changes)
            continue
        integration, config = bundle
        if not platform_secret and not _org_signature_ok(raw_body, signature, config):
            logger.warning("whatsapp account webhook: bad signature for waba %s", waba_id)
            rejected_entries += 1
            counts["skipped"] += len(changes)
            continue

        counts["entries"] += 1
        token = set_context(RequestContext(org_id=integration.org_id, user_id=None))
        try:
            applied = await _apply_entry(
                session,
                org_id=integration.org_id,
                integration_id=integration.id,
                phone_id=config.phone_id,
                entry_time=_entry_time(entry),
                changes=changes,
            )
        finally:
            reset_context(token)
        counts["applied"] += applied
        counts["skipped"] += len(changes) - applied

    if rejected_entries and not counts["entries"]:
        raise InvalidWebhookSignature
    return counts


async def _apply_entry(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    integration_id: uuid.UUID,
    phone_id: str,
    entry_time: datetime | None,
    changes: list[dict[str, Any]],
) -> int:
    """Apply one WABA's changes in its org; returns how many took effect.
    Template changes go through the shared Meta path as one batch."""
    applied = 0
    items: list[MetaTemplateItem] = []
    for change in changes:
        field = change.get("field")
        value = change.get("value")
        if not isinstance(value, dict):
            continue
        if field == PHONE_QUALITY_FIELD:
            event = parse_phone_quality(value, entry_time)
            if event is not None and await apply_webhook_quality_event(
                session,
                org_id=org_id,
                phone_id=phone_id,
                new_quality=event.quality,
                new_tier=event.current_limit,
                occurred_at=event.occurred_at,
            ):
                applied += 1
            continue
        item = parse_template_change(field, value, entry_time)
        if item is not None:
            items.append(item)

    if items:
        result = await apply_meta_snapshot(
            session,
            org_id=org_id,
            items=items,
            observed_at=entry_time or datetime.now(UTC),
            integration_id=integration_id,
        )
        await session.commit()
        await finish_snapshot(result, actor_id=None)
        applied += result.applied
    return applied


def parse_template_change(
    field: str | None, value: dict[str, Any], entry_time: datetime | None
) -> MetaTemplateItem | None:
    """A template status or quality change as a :class:`MetaTemplateItem`.
    Meta sends ``message_template_id`` as a number; it is matched as text.
    ``None`` when the change is malformed."""
    raw_id = value.get("message_template_id")
    name = value.get("message_template_name")
    language = value.get("message_template_language")
    common = {
        "meta_template_id": str(raw_id) if raw_id is not None else None,
        "name": name if isinstance(name, str) else None,
        "language": language if isinstance(language, str) else None,
    }
    if field == TEMPLATE_STATUS_FIELD:
        event = value.get("event")
        if not isinstance(event, str) or not event:
            return None
        reason = value.get("reason")
        return MetaTemplateItem(
            **common,
            status=event,
            rejected_reason=reason if isinstance(reason, str) and reason != "NONE" else None,
        )
    if field == TEMPLATE_QUALITY_FIELD:
        score = value.get("new_quality_score")
        if not isinstance(score, str) or not score:
            return None
        return MetaTemplateItem(**common, quality_score=score, quality_at=entry_time)
    return None


def parse_phone_quality(
    value: dict[str, Any], entry_time: datetime | None
) -> PhoneQualityEvent | None:
    """A ``phone_number_quality_update`` change (``event`` is the new
    quality rating; ``current_limit`` the messaging tier when Meta sends
    it). ``None`` when the change is malformed."""
    quality = value.get("event")
    if not isinstance(quality, str) or not quality:
        return None
    current_limit = value.get("current_limit")
    occurred_at = entry_time
    timestamp = value.get("timestamp")
    if isinstance(timestamp, int | float):
        occurred_at = datetime.fromtimestamp(int(timestamp), tz=UTC)
    return PhoneQualityEvent(
        quality=quality,
        current_limit=current_limit if isinstance(current_limit, str) else None,
        occurred_at=occurred_at,
    )


def _org_signature_ok(
    raw_body: bytes, signature: str | None, config: WhatsAppAccountConfig
) -> bool:
    if not config.app_secret_enc:
        return False
    return verify_meta_signature(raw_body, signature, decrypt(config.app_secret_enc))


def _entries(payload: dict[str, Any]) -> list[dict[str, Any]]:
    entries = payload.get("entry") if isinstance(payload, dict) else None
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _entry_changes(entry: dict[str, Any]) -> list[dict[str, Any]]:
    changes = entry.get("changes")
    return [c for c in changes if isinstance(c, dict)] if isinstance(changes, list) else []


def _changes(payload: dict[str, Any]):
    for entry in _entries(payload):
        for change in _entry_changes(entry):
            yield entry, change


def _entry_time(entry: dict[str, Any]) -> datetime | None:
    raw = entry.get("time")
    if isinstance(raw, int | float):
        return datetime.fromtimestamp(int(raw), tz=UTC)
    return None


__all__ = [
    "ACCOUNT_FIELDS",
    "InvalidWebhookSignature",
    "PhoneQualityEvent",
    "handle_account_webhook",
    "is_account_webhook",
    "parse_phone_quality",
    "parse_template_change",
]
