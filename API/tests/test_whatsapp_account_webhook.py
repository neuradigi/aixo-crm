"""templates-page-refresh Step 6 — the WhatsApp Business Account webhook
dispatcher (``integrations.whatsapp.webhook_service``).

DB-backed: routing reads the real config / integration tables. Payloads
are signed with the same HMAC Meta uses.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy import text as sql_text

from src.app.core.conversations.models import ConversationChannel
from src.app.core.integrations import crypto
from src.app.core.integrations.models import Integration, IntegrationProvider, IntegrationStatus
from src.app.core.integrations.whatsapp import webhook_service
from src.app.core.integrations.whatsapp.models import (
    WhatsAppAccountConfig,
    WhatsAppTemplate,
    WhatsAppTemplateSubmissionStatus,
)
from src.app.core.integrations.whatsapp.webhook_service import (
    InvalidWebhookSignature,
    handle_account_webhook,
)
from src.app.core.templates.models import (
    MessageTemplate,
    TemplateExternalStatus,
    TemplateInternalStatus,
)

pytestmark = pytest.mark.asyncio

PLATFORM_SECRET = "platform-secret"
ENTRY_TIME = 1764500000  # 2025-11-30T10:53:20Z


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture(autouse=True)
def _quiet_side_effects(monkeypatch):
    async def _noop(*_a, **_k):
        return None

    from src.app.core.integrations.whatsapp import template_sync_service

    monkeypatch.setattr(template_sync_service.audit, "log", _noop)
    monkeypatch.setattr(template_sync_service, "notify_external_status_change", _noop)
    monkeypatch.setattr(template_sync_service, "notify_external_status_digest", _noop)


@pytest_asyncio.fixture
async def make_org(test_db):
    """Connected org owning ``waba_id`` with one approved WhatsApp
    template whose Meta id is ``meta_id``; returns ``(org_id, wa_row_id)``."""

    async def _make(*, waba_id: str, meta_id: str, app_secret: str | None = None):
        org_id = uuid.uuid4()
        await test_db.execute(
            sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, 'W', :slug)"),
            {"id": str(org_id), "slug": f"w-{org_id.hex[:6]}"},
        )
        integration = Integration(
            org_id=org_id,
            provider=IntegrationProvider.whatsapp,
            status=IntegrationStatus.connected,
            access_token_enc=crypto.encrypt("token"),
        )
        test_db.add(integration)
        await test_db.flush()
        test_db.add(
            WhatsAppAccountConfig(
                org_id=org_id,
                integration_id=integration.id,
                phone_id=f"phone-{waba_id}",
                waba_id=waba_id,
                display_phone_number="+91 90000 00000",
                app_secret_enc=crypto.encrypt(app_secret) if app_secret else None,
                verify_token="vt",
                api_version="v19.0",
            )
        )
        central = MessageTemplate(
            org_id=org_id,
            name="order_update",
            channel=ConversationChannel.whatsapp,
            body_text="Hi",
            internal_status=TemplateInternalStatus.published,
            external_status=TemplateExternalStatus.pending,
        )
        test_db.add(central)
        await test_db.flush()
        wa_row = WhatsAppTemplate(
            org_id=org_id,
            integration_id=integration.id,
            message_template_id=central.id,
            name="order_update",
            language="en",
            category="UTILITY",
            status="PENDING",
            body="Hi",
            variable_count=0,
            meta_template_id=meta_id,
            submission_status=WhatsAppTemplateSubmissionStatus.pending_review,
        )
        test_db.add(wa_row)
        await test_db.commit()
        return org_id, wa_row.id

    return _make


def _entry(waba_id: str, *changes: dict) -> dict:
    return {"id": waba_id, "time": ENTRY_TIME, "changes": list(changes)}


def _quality(meta_id: int, score: str) -> dict:
    return {
        "field": "message_template_quality_update",
        "value": {
            "previous_quality_score": "UNKNOWN",
            "new_quality_score": score,
            "message_template_id": meta_id,
            "message_template_name": "order_update",
            "message_template_language": "en",
        },
    }


def _status(meta_id: int, event: str) -> dict:
    return {
        "field": "message_template_status_update",
        "value": {"event": event, "message_template_id": meta_id, "reason": "NONE"},
    }


async def _send(test_db, payload: dict, *, secret: str = PLATFORM_SECRET, platform=PLATFORM_SECRET):
    body = json.dumps({"object": "whatsapp_business_account", **payload}).encode()
    return await handle_account_webhook(
        test_db,
        raw_body=body,
        signature=_sign(body, secret),
        payload=json.loads(body),
        platform_secret=platform,
    )


async def _wa_row(test_db, wa_row_id) -> WhatsAppTemplate:
    row = (
        await test_db.execute(select(WhatsAppTemplate).where(WhatsAppTemplate.id == wa_row_id))
    ).scalar_one()
    await test_db.refresh(row)
    return row


async def test_signed_quality_webhook_with_numeric_id_stores_the_score(test_db, make_org):
    _, wa_row_id = await make_org(waba_id="111", meta_id="806312974732579")
    counts = await _send(test_db, {"entry": [_entry("111", _quality(806312974732579, "YELLOW"))]})

    row = await _wa_row(test_db, wa_row_id)
    assert row.quality_score == "YELLOW"
    assert int(row.quality_updated_at.timestamp()) == ENTRY_TIME
    assert counts["applied"] == 1


async def test_bad_platform_signature_is_rejected_before_any_read(test_db, monkeypatch):
    async def _must_not_route(*_a, **_k):
        raise AssertionError("routed before the signature was checked")

    monkeypatch.setattr(webhook_service, "find_org_by_waba_id", _must_not_route)
    with pytest.raises(InvalidWebhookSignature):
        await _send(test_db, {"entry": [_entry("111", _quality(1, "RED"))]}, secret="forged")


async def test_entries_for_two_orgs_each_land_in_their_own_org(test_db, make_org):
    _, row_a = await make_org(waba_id="111", meta_id="9001")
    _, row_b = await make_org(waba_id="222", meta_id="9002")
    await _send(
        test_db,
        {"entry": [_entry("111", _quality(9001, "GREEN")), _entry("222", _quality(9002, "RED"))]},
    )
    assert (await _wa_row(test_db, row_a)).quality_score == "GREEN"
    assert (await _wa_row(test_db, row_b)).quality_score == "RED"


async def test_per_org_secret_entry_signed_by_another_orgs_secret_is_skipped(test_db, make_org):
    _, row_a = await make_org(waba_id="111", meta_id="9001", app_secret="secret-a")
    _, row_b = await make_org(waba_id="222", meta_id="9002", app_secret="secret-b")
    # Signed with org A's secret but carrying an entry for org B too.
    counts = await _send(
        test_db,
        {"entry": [_entry("111", _quality(9001, "GREEN")), _entry("222", _quality(9002, "RED"))]},
        secret="secret-a",
        platform="",
    )
    assert (await _wa_row(test_db, row_a)).quality_score == "GREEN"
    assert (await _wa_row(test_db, row_b)).quality_score is None
    assert counts["entries"] == 1


async def test_unknown_waba_is_a_quiet_no_op(test_db):
    counts = await _send(test_db, {"entry": [_entry("999", _quality(1, "RED"))]})
    assert counts == {"entries": 0, "applied": 0, "skipped": 1}


async def test_status_then_quality_in_one_payload_both_apply(test_db, make_org):
    _, wa_row_id = await make_org(waba_id="111", meta_id="9001")
    await _send(
        test_db, {"entry": [_entry("111", _status(9001, "APPROVED"), _quality(9001, "GREEN"))]}
    )

    row = await _wa_row(test_db, wa_row_id)
    assert row.submission_status == WhatsAppTemplateSubmissionStatus.approved
    assert row.quality_score == "GREEN"


async def test_no_more_than_1000_changes_are_processed(test_db, monkeypatch):
    seen: list[int] = []

    async def _route(_session, *, waba_id):
        return (
            type("I", (), {"org_id": uuid.uuid4(), "id": uuid.uuid4()})(),
            type("C", (), {"phone_id": "p"})(),
        )

    async def _apply(_session, **kwargs):
        seen.append(len(kwargs["changes"]))
        return len(kwargs["changes"])

    monkeypatch.setattr(webhook_service, "find_org_by_waba_id", _route)
    monkeypatch.setattr(webhook_service, "_apply_entry", _apply)
    changes = [_quality(i, "GREEN") for i in range(1001)]
    counts = await _send(test_db, {"entry": [_entry("111", *changes)]})

    assert seen == [1000]
    assert counts["skipped"] == 1
