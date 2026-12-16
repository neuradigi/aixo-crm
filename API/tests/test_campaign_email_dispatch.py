"""Campaigns v1 Step 05 — dispatch helpers + tracking callbacks.

Two groups, both pure Python (no DB):

  1. ``_email_render_context`` from :mod:`core.campaigns.service` +
     the shared template engine's ``resolve``. Confirms an email
     campaign fills the editor's variables (``contact.*``, ``org.*``,
     ``lead.*``) and the bare contact tags older campaigns use.

  2. ``apply_email_status`` from :mod:`core.campaigns.service` against
     a fake AsyncSession. Confirms forward-only status flow +
     set-once timestamps + idempotent replays.

End-to-end dispatch coverage lands with the browser smoke on Ajay's
Workspace + the migration verification below (per repo memory the
pytest suite runs ~12 min, so we lean on unit tests for fast feedback
on the invariants).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from src.app.core.campaigns.models import CampaignMessage, CampaignMessageStatus
from src.app.core.campaigns.service import _email_render_context
from src.app.core.leads.models import LeadSource, LeadStatus
from src.app.core.templates.variables import resolve

# --- Email render context ----------------------------------------------


@dataclass
class _Contact:
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    full_name: str = "Aditi Sharma"
    email: str | None = "aditi@example.com"
    phone: str | None = "+919876543210"
    source: str | None = None
    custom_data: dict[str, Any] = field(default_factory=lambda: {"size": "3BHK"})


@dataclass
class _Lead:
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    status: LeadStatus = LeadStatus.active
    source: LeadSource = LeadSource.meta_ads
    lead_score: int | None = 40
    budget: int | None = None
    custom_data: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Org:
    name: str = "Ajay OG"
    support_email: str = ""


async def _context(lead: _Lead | None = None) -> dict[str, Any]:
    # Contact + lead are preloaded, so no session is needed.
    return await _email_render_context(
        None,  # type: ignore[arg-type]
        org=_Org(),  # type: ignore[arg-type]
        contact=_Contact(),  # type: ignore[arg-type]
        lead=lead,  # type: ignore[arg-type]
        sender_email="sales@example.com",
    )


class TestEmailRenderContext:
    @pytest.mark.asyncio
    async def test_editor_variables_fill(self):
        ctx = await _context(_Lead())
        out = resolve(
            "Hi {{contact.first_name}}, from {{org.name}} ({{lead.source}}, {{lead.status}})",
            ctx,
            autoescape=False,
        )
        assert out == "Hi Aditi, from Ajay OG (meta_ads, active)"

    @pytest.mark.asyncio
    async def test_bare_contact_tags_still_fill(self):
        ctx = await _context()
        out = resolve("Hi {{first_name}} {{last_name}}, {{custom_data.size}}", ctx)
        assert out == "Hi Aditi Sharma, 3BHK"

    @pytest.mark.asyncio
    async def test_contact_without_open_lead_leaves_lead_tags_blank(self):
        ctx = await _context()
        assert resolve("[{{lead.source}}]", ctx) == "[]"


# --- apply_email_status --------------------------------------------------


class _StubResult:
    def __init__(self, row: CampaignMessage | None):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


class _StubSession:
    """AsyncSession stand-in that returns a pre-loaded CampaignMessage
    row from ``execute`` and records ``commit`` calls. Enough surface
    for ``apply_email_status`` to run without a real DB."""

    def __init__(self, *, row: CampaignMessage | None):
        self._row = row
        self.commits = 0

    async def execute(self, _stmt):  # noqa: ANN001 — statement opaque here
        return _StubResult(self._row)

    async def commit(self):
        self.commits += 1


def _make_row(**overrides: Any) -> CampaignMessage:
    row = CampaignMessage(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        campaign_id=uuid.uuid4(),
        contact_id=uuid.uuid4(),
        channel_message_id="msg-123",
        status=CampaignMessageStatus.sent,
        sent_at=datetime.now(UTC),
    )
    for k, v in overrides.items():
        setattr(row, k, v)
    return row


class TestApplyEmailStatus:
    """Runs ``apply_email_status`` against a fake session — no DB."""

    @pytest.mark.asyncio
    async def test_delivered_transitions_and_stamps(self):
        from src.app.core.campaigns.service import apply_email_status

        row = _make_row()
        session = _StubSession(row=row)
        ts = datetime.now(UTC)
        changed = await apply_email_status(
            session,
            channel_message_id="msg-123",
            email_status="delivered",
            timestamp=ts,
        )
        assert changed is True
        assert row.status == CampaignMessageStatus.delivered
        assert row.delivered_at == ts
        assert session.commits == 1

    @pytest.mark.asyncio
    async def test_opened_forward_only(self):
        from src.app.core.campaigns.service import apply_email_status

        row = _make_row(status=CampaignMessageStatus.delivered)
        session = _StubSession(row=row)
        ts = datetime.now(UTC)
        changed = await apply_email_status(
            session,
            channel_message_id="msg-123",
            email_status="opened",
            timestamp=ts,
        )
        assert changed is True
        assert row.status == CampaignMessageStatus.opened
        assert row.opened_at == ts

    @pytest.mark.asyncio
    async def test_opened_idempotent_replay(self):
        from src.app.core.campaigns.service import apply_email_status

        row = _make_row(
            status=CampaignMessageStatus.opened,
            opened_at=datetime(2026, 7, 16, 10, 0, tzinfo=UTC),
        )
        session = _StubSession(row=row)
        later = datetime(2026, 7, 16, 11, 0, tzinfo=UTC)
        changed = await apply_email_status(
            session,
            channel_message_id="msg-123",
            email_status="opened",
            timestamp=later,
        )
        # No change — status already opened, opened_at already set.
        assert changed is False
        assert row.opened_at == datetime(2026, 7, 16, 10, 0, tzinfo=UTC)
        assert session.commits == 0

    @pytest.mark.asyncio
    async def test_clicked_transitions_from_opened(self):
        from src.app.core.campaigns.service import apply_email_status

        row = _make_row(status=CampaignMessageStatus.opened)
        session = _StubSession(row=row)
        ts = datetime.now(UTC)
        changed = await apply_email_status(
            session,
            channel_message_id="msg-123",
            email_status="clicked",
            timestamp=ts,
        )
        assert changed is True
        assert row.status == CampaignMessageStatus.clicked
        assert row.first_click_at == ts

    @pytest.mark.asyncio
    async def test_bounced_flips_failed_and_stamps_type(self):
        from src.app.core.campaigns.service import apply_email_status

        row = _make_row()
        session = _StubSession(row=row)
        ts = datetime.now(UTC)
        changed = await apply_email_status(
            session,
            channel_message_id="msg-123",
            email_status="bounced",
            timestamp=ts,
            bounce_type="hard",
        )
        assert changed is True
        assert row.status == CampaignMessageStatus.failed
        assert row.bounced_at == ts
        assert row.bounce_type == "hard"
        assert row.error is not None

    @pytest.mark.asyncio
    async def test_late_delivered_on_failed_row_is_noop(self):
        from src.app.core.campaigns.service import apply_email_status

        row = _make_row(status=CampaignMessageStatus.failed)
        session = _StubSession(row=row)
        changed = await apply_email_status(
            session,
            channel_message_id="msg-123",
            email_status="delivered",
            timestamp=datetime.now(UTC),
        )
        assert changed is False
        assert row.status == CampaignMessageStatus.failed

    @pytest.mark.asyncio
    async def test_unknown_message_id_returns_false(self):
        from src.app.core.campaigns.service import apply_email_status

        session = _StubSession(row=None)
        changed = await apply_email_status(
            session,
            channel_message_id="never-sent",
            email_status="delivered",
            timestamp=datetime.now(UTC),
        )
        assert changed is False

    @pytest.mark.asyncio
    async def test_unknown_status_returns_false(self):
        from src.app.core.campaigns.service import apply_email_status

        row = _make_row()
        session = _StubSession(row=row)
        changed = await apply_email_status(
            session,
            channel_message_id="msg-123",
            email_status="not-a-real-status",
            timestamp=datetime.now(UTC),
        )
        assert changed is False
        assert session.commits == 0

    @pytest.mark.asyncio
    async def test_empty_channel_message_id_returns_false(self):
        from src.app.core.campaigns.service import apply_email_status

        session = _StubSession(row=_make_row())
        changed = await apply_email_status(
            session,
            channel_message_id="",
            email_status="delivered",
            timestamp=datetime.now(UTC),
        )
        assert changed is False
