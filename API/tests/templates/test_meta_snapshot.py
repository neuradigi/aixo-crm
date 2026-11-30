"""templates-page-refresh Step 4 — ``apply_meta_snapshot``, the one path
from Meta's template data to our rows.

Runs against the real test DB so the batched ``FOR UPDATE`` reads and the
writes are Postgres's, not mocked. Notifications and audit are captured
by monkeypatching the names ``template_sync_service`` calls.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select
from sqlalchemy import text as sql_text

from src.app.core.conversations.models import ConversationChannel
from src.app.core.integrations.whatsapp import template_sync_service as sync_service
from src.app.core.integrations.whatsapp.models import (
    WhatsAppTemplate,
    WhatsAppTemplateSubmissionStatus,
)
from src.app.core.integrations.whatsapp.template_sync_service import (
    MetaTemplateItem,
    apply_meta_snapshot,
    finish_snapshot,
)
from src.app.core.templates.models import (
    MessageTemplate,
    MessageTemplateReview,
    TemplateCategory,
    TemplateExternalStatus,
    TemplateInternalStatus,
)
from tests.conftest import test_engine

pytestmark = pytest.mark.asyncio

_NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def org_id(test_db):
    org = uuid.uuid4()
    await test_db.execute(
        sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, 'S', :slug)"),
        {"id": str(org), "slug": f"s-{org.hex[:6]}"},
    )
    await test_db.commit()
    return org


@pytest_asyncio.fixture
async def integration_id(test_db, org_id):
    integration = uuid.uuid4()
    await test_db.execute(
        sql_text(
            "INSERT INTO tbl_integrations (id, org_id, provider, status) "
            "VALUES (:id, :org, 'whatsapp', 'connected')"
        ),
        {"id": str(integration), "org": str(org_id)},
    )
    await test_db.commit()
    return integration


@pytest.fixture
def sent(monkeypatch):
    """Capture what finish_snapshot sends: single alerts, digests, audits."""
    captured: dict[str, list] = {"single": [], "digest": [], "audit": []}

    async def _single(**kwargs):
        captured["single"].append(kwargs)

    async def _digest(**kwargs):
        captured["digest"].append(kwargs)

    async def _audit(action, **kwargs):
        captured["audit"].append((action, kwargs))

    monkeypatch.setattr(sync_service, "notify_external_status_change", _single)
    monkeypatch.setattr(sync_service, "notify_external_status_digest", _digest)
    monkeypatch.setattr(sync_service.audit, "log", _audit)
    return captured


async def _pair(
    test_db,
    org_id,
    integration_id,
    name: str,
    *,
    meta_id: str,
    internal=TemplateInternalStatus.published,
    external=TemplateExternalStatus.pending,
    wa_status=WhatsAppTemplateSubmissionStatus.pending_review,
    wa_category="UTILITY",
    category=TemplateCategory.transactional,
    synced_at=_NOW - timedelta(hours=1),
    quality: tuple[str, datetime] | None = None,
) -> tuple[MessageTemplate, WhatsAppTemplate]:
    central = MessageTemplate(
        org_id=org_id,
        name=name,
        channel=ConversationChannel.whatsapp,
        body_text="Hi",
        internal_status=internal,
        external_status=external,
        category=category,
    )
    test_db.add(central)
    await test_db.flush()
    wa_row = WhatsAppTemplate(
        org_id=org_id,
        integration_id=integration_id,
        message_template_id=central.id,
        name=name,
        language="en",
        category=wa_category,
        status="PENDING",
        body="Hi",
        variable_count=0,
        meta_template_id=meta_id,
        submission_status=wa_status,
        last_synced_at=synced_at,
        quality_score=quality[0] if quality else None,
        quality_updated_at=quality[1] if quality else None,
    )
    test_db.add(wa_row)
    await test_db.commit()
    return central, wa_row


async def _apply(test_db, org_id, *items, observed_at=_NOW):
    result = await apply_meta_snapshot(
        test_db, org_id=org_id, items=list(items), observed_at=observed_at
    )
    await test_db.commit()
    return result


# --- status ---------------------------------------------------------------


async def test_rejection_updates_both_rows_alerts_once_and_writes_no_review(
    test_db, org_id, integration_id, sent
):
    central, wa_row = await _pair(
        test_db,
        org_id,
        integration_id,
        "promo",
        meta_id="m-1",
        external=TemplateExternalStatus.approved,
        wa_status=WhatsAppTemplateSubmissionStatus.approved,
    )
    result = await _apply(
        test_db,
        org_id,
        MetaTemplateItem(meta_template_id="m-1", status="REJECTED", rejected_reason="Spammy"),
    )
    await finish_snapshot(result, actor_id=None)

    await test_db.refresh(central)
    await test_db.refresh(wa_row)
    assert wa_row.submission_status == WhatsAppTemplateSubmissionStatus.rejected
    assert wa_row.status == "REJECTED"
    assert wa_row.rejection_reason == "Spammy"
    assert central.external_status == TemplateExternalStatus.rejected
    assert result.status_changed == 1
    assert len(sent["single"]) == 1
    assert sent["single"][0]["rejection_reason"] == "Spammy"
    assert sent["digest"] == []
    reviews = await test_db.scalar(select(func.count()).select_from(MessageTemplateReview))
    assert reviews == 0
    [(action, audit_kwargs)] = sent["audit"]
    assert action == "integration.whatsapp.templates_meta_applied"
    assert audit_kwargs["after"]["status_changed"] == 1


async def test_archived_template_gets_whatsapp_data_but_no_status_or_alert(
    test_db, org_id, integration_id, sent
):
    central, wa_row = await _pair(
        test_db,
        org_id,
        integration_id,
        "old",
        meta_id="m-2",
        internal=TemplateInternalStatus.archived,
        external=TemplateExternalStatus.approved,
    )
    result = await _apply(
        test_db, org_id, MetaTemplateItem(meta_template_id="m-2", status="PAUSED")
    )
    await finish_snapshot(result, actor_id=None)

    await test_db.refresh(central)
    await test_db.refresh(wa_row)
    assert wa_row.submission_status == WhatsAppTemplateSubmissionStatus.paused
    assert central.external_status == TemplateExternalStatus.approved
    assert sent["single"] == [] and sent["digest"] == []


async def test_template_reset_for_resubmit_stays_not_applicable(
    test_db, org_id, integration_id, sent
):
    central, _ = await _pair(
        test_db,
        org_id,
        integration_id,
        "retry",
        meta_id="m-3",
        internal=TemplateInternalStatus.draft,
        external=TemplateExternalStatus.n_a,
        wa_status=WhatsAppTemplateSubmissionStatus.rejected,
    )
    result = await _apply(
        test_db, org_id, MetaTemplateItem(meta_template_id="m-3", status="REJECTED")
    )

    await test_db.refresh(central)
    assert central.external_status == TemplateExternalStatus.n_a
    assert result.alerts == []


async def test_observation_older_than_the_last_sync_changes_nothing(
    test_db, org_id, integration_id, sent
):
    central, wa_row = await _pair(
        test_db, org_id, integration_id, "fresh", meta_id="m-4", synced_at=_NOW
    )
    result = await _apply(
        test_db,
        org_id,
        MetaTemplateItem(meta_template_id="m-4", status="REJECTED"),
        observed_at=_NOW - timedelta(minutes=5),
    )

    await test_db.refresh(central)
    await test_db.refresh(wa_row)
    assert wa_row.submission_status == WhatsAppTemplateSubmissionStatus.pending_review
    assert central.external_status == TemplateExternalStatus.pending
    assert result.applied == 0


async def test_unknown_template_and_unknown_status_are_skipped(
    test_db, org_id, integration_id, sent
):
    _, wa_row = await _pair(test_db, org_id, integration_id, "known", meta_id="m-5")
    result = await _apply(
        test_db,
        org_id,
        MetaTemplateItem(meta_template_id="nobody", status="APPROVED"),
        MetaTemplateItem(meta_template_id="m-5", status="FROM_MARS"),
    )
    await test_db.refresh(wa_row)
    assert result.unmatched == 1
    assert result.applied == 0
    assert wa_row.submission_status == WhatsAppTemplateSubmissionStatus.pending_review


# --- category ---------------------------------------------------------------


async def test_meta_recategorisation_moves_both_categories(test_db, org_id, integration_id, sent):
    central, wa_row = await _pair(test_db, org_id, integration_id, "util", meta_id="m-6")
    await _apply(test_db, org_id, MetaTemplateItem(meta_template_id="m-6", category="MARKETING"))

    await test_db.refresh(central)
    await test_db.refresh(wa_row)
    assert wa_row.category == "MARKETING"
    assert central.category == TemplateCategory.marketing


async def test_unchanged_meta_category_keeps_the_operators_choice(
    test_db, org_id, integration_id, sent
):
    central, _ = await _pair(
        test_db,
        org_id,
        integration_id,
        "svc",
        meta_id="m-7",
        wa_category="utility",
        category=TemplateCategory.service,
    )
    await _apply(test_db, org_id, MetaTemplateItem(meta_template_id="m-7", category="UTILITY"))

    await test_db.refresh(central)
    assert central.category == TemplateCategory.service


# --- quality ------------------------------------------------------------------


async def test_quality_object_is_stored_with_its_date(test_db, org_id, integration_id, sent):
    _, wa_row = await _pair(test_db, org_id, integration_id, "q", meta_id="m-8")
    measured = int(datetime(2026, 11, 29, 8, 0, tzinfo=UTC).timestamp())
    item = MetaTemplateItem.from_graph(
        {
            "id": "m-8",
            "name": "q",
            "language": "en",
            "status": "APPROVED",
            "rejected_reason": "NONE",
            "quality_score": {"score": "YELLOW", "date": measured},
        }
    )
    assert item.rejected_reason is None
    result = await _apply(test_db, org_id, item)

    await test_db.refresh(wa_row)
    assert wa_row.quality_score == "YELLOW"
    assert wa_row.quality_updated_at == datetime(2026, 11, 29, 8, 0, tzinfo=UTC)
    assert result.quality_changed == 1


async def test_older_quality_is_ignored(test_db, org_id, integration_id, sent):
    _, wa_row = await _pair(
        test_db, org_id, integration_id, "q2", meta_id="m-9", quality=("GREEN", _NOW)
    )
    await _apply(
        test_db,
        org_id,
        MetaTemplateItem(
            meta_template_id="m-9", quality_score="RED", quality_at=_NOW - timedelta(days=1)
        ),
    )
    await test_db.refresh(wa_row)
    assert wa_row.quality_score == "GREEN"


async def test_unknown_quality_value_is_not_stored(test_db, org_id, integration_id, sent):
    _, wa_row = await _pair(test_db, org_id, integration_id, "q3", meta_id="m-10")
    result = await _apply(
        test_db, org_id, MetaTemplateItem(meta_template_id="m-10", quality_score="PURPLE")
    )
    await test_db.refresh(wa_row)
    assert wa_row.quality_score is None
    assert result.applied == 0


# --- batching --------------------------------------------------------------


async def test_several_moved_templates_send_one_digest(test_db, org_id, integration_id, sent):
    items = []
    for i in range(3):
        await _pair(
            test_db,
            org_id,
            integration_id,
            f"batch-{i}",
            meta_id=f"b-{i}",
            external=TemplateExternalStatus.approved,
        )
        items.append(MetaTemplateItem(meta_template_id=f"b-{i}", status="PAUSED"))
    result = await _apply(test_db, org_id, *items)
    await finish_snapshot(result, actor_id=None)

    assert sent["single"] == []
    [digest] = sent["digest"]
    assert len(digest["changes"]) == 3


async def test_query_count_does_not_grow_with_the_batch(test_db, org_id, integration_id, sent):
    async def queries_for(prefix: str, n: int) -> int:
        items = []
        for i in range(n):
            await _pair(
                test_db,
                org_id,
                integration_id,
                f"{prefix}-{i}",
                meta_id=f"{prefix}-{i}",
            )
            items.append(MetaTemplateItem(meta_template_id=f"{prefix}-{i}", status="APPROVED"))
        count = 0

        def _count(*_args):
            nonlocal count
            count += 1

        event.listen(test_engine.sync_engine, "before_cursor_execute", _count)
        try:
            await _apply(test_db, org_id, *items)
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", _count)
        return count

    assert await queries_for("one", 1) == await queries_for("many", 50)
