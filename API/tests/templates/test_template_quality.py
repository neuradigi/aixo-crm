"""templates-page-refresh Step 3 — WhatsApp template quality columns.

* Migration ``0249`` adds (and drops) exactly the two columns the ORM
  declares.
* The score is output only: the write payload refuses it.
* A score never outlives its submission: ``prepare_resubmit`` and a new
  ``submit_for_approval`` both clear it.
* List rows and the single read expose it on ``TemplateRead.whatsapp``.
"""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy import text as sql_text

from src.app.core.conversations.models import ConversationChannel
from src.app.core.integrations.whatsapp import templates_service as wa_templates_service
from src.app.core.integrations.whatsapp.models import (
    WhatsAppTemplate,
    WhatsAppTemplateSubmissionStatus,
)
from src.app.core.templates import service as templates_service
from src.app.core.templates import sync_service as templates_sync
from src.app.core.templates.models import (
    MessageTemplate,
    TemplateExternalStatus,
    TemplateInternalStatus,
)
from src.app.core.templates.schemas import (
    TemplateCreate,
    TemplateRead,
    WhatsAppExtensionPayload,
)

_MIGRATION = (
    Path(__file__).resolve().parents[2] / "alembic" / "versions" / "0249_wa_template_quality.py"
)
_MEASURED_AT = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)


# --- migration ↔ model ----------------------------------------------------


class _RecordingOp:
    def __init__(self) -> None:
        self.added: list = []
        self.dropped: list[tuple[str, str]] = []

    def add_column(self, table, column) -> None:
        self.added.append((table, column))

    def drop_column(self, table, name) -> None:
        self.dropped.append((table, name))


def test_migration_adds_and_drops_the_model_columns():
    spec = importlib.util.spec_from_file_location("migration_0249", _MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    recorder = _RecordingOp()
    migration.op = recorder

    migration.upgrade()
    model_columns = WhatsAppTemplate.__table__.columns
    assert {table for table, _ in recorder.added} == {"tbl_whatsapp_templates"}
    for _, column in recorder.added:
        model_column = model_columns[column.name]
        assert column.nullable and model_column.nullable
        assert type(column.type) is type(model_column.type)
    assert {c.name for _, c in recorder.added} == {"quality_score", "quality_updated_at"}
    assert model_columns["quality_score"].type.length == 16
    assert model_columns["quality_updated_at"].type.timezone is True

    migration.downgrade()
    assert sorted(recorder.dropped) == [
        ("tbl_whatsapp_templates", "quality_score"),
        ("tbl_whatsapp_templates", "quality_updated_at"),
    ]


# --- output only ---------------------------------------------------------


def test_write_payload_refuses_quality_score():
    with pytest.raises(ValidationError, match="quality_score"):
        WhatsAppExtensionPayload.model_validate({"quality_score": "GREEN"})
    with pytest.raises(ValidationError, match="quality_score"):
        TemplateCreate.model_validate(
            {
                "name": "x",
                "channel": "whatsapp",
                "body_text": "Hi",
                "whatsapp": {"quality_score": "GREEN"},
            }
        )


# --- cleared on a new submission -------------------------------------------


class _FakeSession:
    async def commit(self) -> None:
        return None

    async def refresh(self, _row) -> None:
        return None


@pytest.mark.asyncio
async def test_new_submission_clears_quality(monkeypatch):
    row = WhatsAppTemplate(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        integration_id=uuid.uuid4(),
        name="promo_1",
        language="en",
        category="MARKETING",
        status="REJECTED",
        body="Hello there",
        variable_count=0,
        meta_template_id="old-meta-id",
        submission_status=WhatsAppTemplateSubmissionStatus.rejected,
        quality_score="RED",
        quality_updated_at=_MEASURED_AT,
    )

    class _FakeClient:
        def __init__(self, **_kwargs) -> None:
            pass

        async def submit_template(self, **_kwargs):
            return {"id": "new-meta-id", "status": "PENDING"}

    async def _row(_session, _template_id):
        return row

    async def _bundle(_session):
        return SimpleNamespace(access_token_enc="enc"), SimpleNamespace(
            api_version="v19.0", waba_id="900800700600500"
        )

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(wa_templates_service, "get_template_or_404", _row)
    monkeypatch.setattr(wa_templates_service, "_resolve_active_bundle", _bundle)
    monkeypatch.setattr(wa_templates_service, "decrypt", lambda _v: "token")
    monkeypatch.setattr(wa_templates_service, "MetaGraphClient", _FakeClient)
    monkeypatch.setattr(wa_templates_service.audit, "log", _noop)

    await wa_templates_service.submit_for_approval(
        _FakeSession(),  # type: ignore[arg-type]
        actor_id=uuid.uuid4(),
        template_id=row.id,
        app_id="app",
        app_secret="secret",
    )

    assert row.meta_template_id == "new-meta-id"
    assert row.quality_score is None
    assert row.quality_updated_at is None


# --- DB-backed: resubmit + read surfaces ------------------------------------


@pytest_asyncio.fixture
async def org_id(test_db):
    org = uuid.uuid4()
    await test_db.execute(
        sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, 'Q', :slug)"),
        {"id": str(org), "slug": f"q-{org.hex[:6]}"},
    )
    await test_db.commit()
    return org


async def _wa_template_with_score(
    test_db,
    org_id: uuid.UUID,
    *,
    internal: TemplateInternalStatus,
    external: TemplateExternalStatus,
    score: str,
) -> tuple[MessageTemplate, WhatsAppTemplate]:
    template = MessageTemplate(
        org_id=org_id,
        name="order_update",
        channel=ConversationChannel.whatsapp,
        body_text="Your order shipped",
        internal_status=internal,
        external_status=external,
    )
    test_db.add(template)
    await test_db.flush()
    integration_id = uuid.uuid4()
    await test_db.execute(
        sql_text(
            "INSERT INTO tbl_integrations (id, org_id, provider, status) "
            "VALUES (:id, :org, 'whatsapp', 'connected')"
        ),
        {"id": str(integration_id), "org": str(org_id)},
    )
    wa_row = WhatsAppTemplate(
        org_id=org_id,
        integration_id=integration_id,
        message_template_id=template.id,
        name=template.name,
        language="en",
        category="UTILITY",
        status="APPROVED",
        body=template.body_text,
        variable_count=0,
        meta_template_id="meta-77",
        quality_score=score,
        quality_updated_at=_MEASURED_AT,
    )
    test_db.add(wa_row)
    await test_db.commit()
    return template, wa_row


@pytest.mark.asyncio
async def test_prepare_resubmit_clears_quality(test_db, org_id):
    template, wa_row = await _wa_template_with_score(
        test_db,
        org_id,
        internal=TemplateInternalStatus.published,
        external=TemplateExternalStatus.rejected,
        score="RED",
    )

    await templates_sync.prepare_resubmit(
        test_db, org_id=org_id, template_id=template.id, user_id=None
    )

    stored = (
        await test_db.execute(
            select(WhatsAppTemplate.quality_score, WhatsAppTemplate.quality_updated_at).where(
                WhatsAppTemplate.id == wa_row.id
            )
        )
    ).one()
    assert tuple(stored) == (None, None)


@pytest.mark.asyncio
async def test_list_and_single_read_expose_quality(test_db, org_id):
    template, _ = await _wa_template_with_score(
        test_db,
        org_id,
        internal=TemplateInternalStatus.published,
        external=TemplateExternalStatus.approved,
        score="YELLOW",
    )

    rows, _ = await templates_service.list_templates(test_db, org_id=org_id)
    [(listed, _)] = rows
    listed_read = TemplateRead.model_validate(listed)
    assert listed_read.whatsapp.quality_score == "YELLOW"
    assert listed_read.whatsapp.quality_updated_at == _MEASURED_AT

    single = await templates_service.get_template(test_db, org_id=org_id, template_id=template.id)
    await templates_service._load_read_extras(test_db, template=single)
    single_read = TemplateRead.model_validate(single)
    assert single_read.whatsapp.quality_score == "YELLOW"
