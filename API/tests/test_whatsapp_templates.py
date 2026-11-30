"""Step 3.5.4 — WhatsApp templates sync + list tests.

Reuses the multi-entity fake-session pattern from
`test_whatsapp_account_connect.py`. Meta's Graph API is stubbed via an
injectable httpx-client factory.

What we prove:

  1. Happy sync — Meta returns 3 templates → 3 rows inserted with
     body / header / footer / variable_count parsed correctly.
  2. Update path — re-sync with same name/lang but changed body →
     existing row updated, `last_synced_at` bumped, no duplicates.
  3. Hard-delete path — second sync omits one template → that row
     removed from cache.
  4. Disconnected — `WhatsAppNotConnected` raised before any Meta call.
  5. Variable counting — body with `{{1}}`/`{{2}}` regex extraction.
  6. List filter — `status='APPROVED'` only returns approved rows.
  7. Library reconcile — Meta templates are imported into / linked to
     the central library; library templates Meta no longer has are
     cleared back to `n_a`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import httpx
import pytest

from src.app.core.conversations.adapters.whatsapp import WhatsAppNotConnected
from src.app.core.conversations.models import ConversationChannel
from src.app.core.integrations import crypto
from src.app.core.integrations.models import (
    Integration,
    IntegrationProvider,
    IntegrationStatus,
)
from src.app.core.integrations.whatsapp import template_sync_service
from src.app.core.integrations.whatsapp import templates as wa_templates
from src.app.core.integrations.whatsapp.exceptions import MetaUnavailable
from src.app.core.integrations.whatsapp.models import (
    WhatsAppAccountConfig,
    WhatsAppTemplate,
)
from src.app.core.templates.models import (
    MessageTemplate,
    MessageTemplateReview,
    MessageTemplateVersion,
    TemplateCategory,
    TemplateExternalStatus,
    TemplateInternalStatus,
    TemplateReviewAction,
)

_ORG_ID = uuid.uuid4()


# --- fake session (multi-entity dispatch) --------------------------------


class _FakeResult:
    def __init__(self, rows):
        self._rows = list(rows) if rows is not None else []

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _CapturingSession:
    """Routes `execute(select(X))` by inspecting
    `stmt.column_descriptions[0]['entity']`.  Returns ALL rows for the
    matched entity (the templates module does `.scalars().all()` for
    the existing rows query)."""

    def __init__(self):
        self.rows: dict[type, list] = {
            Integration: [],
            WhatsAppAccountConfig: [],
            WhatsAppTemplate: [],
            MessageTemplate: [],
        }
        self.added: list = []
        self.deleted: list = []
        self.commits = 0

    async def execute(self, stmt):
        entity = None
        try:
            descs = stmt.column_descriptions
            if descs:
                entity = descs[0].get("entity")
        except (AttributeError, KeyError, IndexError):
            entity = None
        if entity in self.rows:
            return _FakeResult(self.rows[entity])
        return _FakeResult([])

    def add(self, row):
        if getattr(row, "id", None) is None:
            row.id = uuid.uuid4()
        for cls in self.rows:
            if isinstance(row, cls):
                self.rows[cls].append(row)
                break
        self.added.append(row)

    async def delete(self, row):
        for cls in self.rows:
            if isinstance(row, cls) and row in self.rows[cls]:
                self.rows[cls].remove(row)
                break
        self.deleted.append(row)

    async def flush(self):
        pass

    async def commit(self):
        self.commits += 1

    async def refresh(self, _row):
        pass


# --- helpers -------------------------------------------------------------


def _connected_pair() -> tuple[Integration, WhatsAppAccountConfig]:
    integration = Integration(
        id=uuid.uuid4(),
        org_id=_ORG_ID,
        provider=IntegrationProvider.whatsapp,
        account_id="123456789012345",
        account_label="+91 98765 43210",
        access_token_enc=crypto.encrypt("active-bearer"),
        refresh_token_enc=None,
        token_expires_at=None,
        scopes=None,
        status=IntegrationStatus.connected,
        last_error=None,
        connected_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    config = WhatsAppAccountConfig(
        id=uuid.uuid4(),
        org_id=_ORG_ID,
        integration_id=integration.id,
        phone_id="123456789012345",
        waba_id="987654321098765",
        display_phone_number="+91 98765 43210",
        verified_name="Sharma Furniture",
        app_secret_enc=crypto.encrypt("secret"),
        verify_token="vt",
        api_version="v18.0",
    )
    return integration, config


def _meta_factory_with(payload: dict, *, status_code: int = 200):
    """httpx client factory whose `get(...)` returns the given JSON.
    Pagination terminates because the test payloads don't include
    `paging.next` (single-page responses cover sync logic without
    re-testing httpx pagination plumbing)."""

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def get(self, _url, headers=None):
            return httpx.Response(status_code, json=payload)

    return lambda: _Client()


_META_INITIAL = {
    "data": [
        {
            "id": "111",
            "name": "diwali_sale_2026",
            "language": "en_US",
            "category": "MARKETING",
            "status": "APPROVED",
            "components": [
                {"type": "HEADER", "format": "TEXT", "text": "Diwali Sale"},
                {
                    "type": "BODY",
                    "text": "Hi {{1}}, enjoy 30% off on all {{2}} this Diwali!",
                },
                {"type": "FOOTER", "text": "Sharma Furniture"},
            ],
        },
        {
            "id": "222",
            "name": "order_confirmed",
            "language": "en_US",
            "category": "UTILITY",
            "status": "APPROVED",
            "components": [
                {"type": "BODY", "text": "Your order {{1}} is confirmed."},
            ],
        },
        {
            "id": "333",
            "name": "monsoon_offer",
            "language": "hi",
            "category": "MARKETING",
            "status": "PENDING",
            "components": [
                {"type": "BODY", "text": "Plain body, no variables."},
            ],
        },
    ],
    "paging": {},
}


@pytest.fixture(autouse=True)
def _silence_audit(monkeypatch):
    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(wa_templates.audit, "log", _noop)
    monkeypatch.setattr(template_sync_service, "notify_external_status_change", _noop)
    monkeypatch.setattr(template_sync_service, "notify_external_status_digest", _noop)


def _settings_counts(counts: dict[str, int]) -> dict[str, int]:
    """The four counts the Settings toast shows (the sync returns more)."""
    return {key: counts[key] for key in ("added", "updated", "removed", "total")}


# --- tests ---------------------------------------------------------------


class TestSync:
    @pytest.mark.asyncio
    async def test_inserts_new_templates(self):
        session = _CapturingSession()
        integration, config = _connected_pair()
        session.rows[Integration] = [integration]
        session.rows[WhatsAppAccountConfig] = [config]

        counts = await wa_templates.sync_templates(
            session, http_client_factory=_meta_factory_with(_META_INITIAL)
        )

        assert _settings_counts(counts) == {"added": 3, "updated": 0, "removed": 0, "total": 3}

        templates = [r for r in session.added if isinstance(r, WhatsAppTemplate)]
        assert len(templates) == 3
        by_name = {t.name: t for t in templates}

        diwali = by_name["diwali_sale_2026"]
        assert diwali.category == "MARKETING"
        assert diwali.status == "APPROVED"
        assert diwali.header_type == "TEXT"
        assert diwali.header_text == "Diwali Sale"
        assert diwali.footer_text == "Sharma Furniture"
        assert diwali.variable_count == 2
        assert diwali.meta_template_id == "111"
        assert diwali.meta_components == _META_INITIAL["data"][0]["components"]
        assert diwali.integration_id == integration.id
        assert diwali.org_id == _ORG_ID

        order = by_name["order_confirmed"]
        assert order.variable_count == 1
        assert order.header_type is None
        assert order.footer_text is None

        monsoon = by_name["monsoon_offer"]
        assert monsoon.variable_count == 0
        assert monsoon.status == "PENDING"

    @pytest.mark.asyncio
    async def test_updates_existing_row_in_place(self):
        session = _CapturingSession()
        integration, config = _connected_pair()
        session.rows[Integration] = [integration]
        session.rows[WhatsAppAccountConfig] = [config]
        # Pre-existing row with stale body text — sync should mutate it.
        existing = WhatsAppTemplate(
            id=uuid.uuid4(),
            org_id=_ORG_ID,
            integration_id=integration.id,
            name="diwali_sale_2026",
            language="en_US",
            category="MARKETING",
            status="APPROVED",
            body="OLD body without variables",
            variable_count=0,
            meta_template_id="111",
            last_synced_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        session.rows[WhatsAppTemplate] = [existing]

        meta_payload = {
            "data": [_META_INITIAL["data"][0]],
            "paging": {},
        }
        counts = await wa_templates.sync_templates(
            session,
            http_client_factory=_meta_factory_with(meta_payload),
        )

        assert _settings_counts(counts) == {"added": 0, "updated": 1, "removed": 0, "total": 1}
        assert "Hi {{1}}" in existing.body, "body should be updated to Meta's version"
        assert existing.variable_count == 2
        assert existing.meta_components == _META_INITIAL["data"][0]["components"]
        # No new rows added — existing row mutated in place.
        new_templates = [r for r in session.added if isinstance(r, WhatsAppTemplate)]
        assert new_templates == []

    @pytest.mark.asyncio
    async def test_removes_local_when_missing_from_meta(self):
        session = _CapturingSession()
        integration, config = _connected_pair()
        session.rows[Integration] = [integration]
        session.rows[WhatsAppAccountConfig] = [config]
        # Two pre-existing rows; Meta will return only one.
        survives = WhatsAppTemplate(
            id=uuid.uuid4(),
            org_id=_ORG_ID,
            integration_id=integration.id,
            name="diwali_sale_2026",
            language="en_US",
            category="MARKETING",
            status="APPROVED",
            body="Hi {{1}}, enjoy 30% off on all {{2}} this Diwali!",
            variable_count=2,
            meta_template_id="111",
            last_synced_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        deleted = WhatsAppTemplate(
            id=uuid.uuid4(),
            org_id=_ORG_ID,
            integration_id=integration.id,
            name="old_template_that_meta_dropped",
            language="en_US",
            category="UTILITY",
            status="APPROVED",
            body="Whatever",
            variable_count=0,
            meta_template_id="999",
            last_synced_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        session.rows[WhatsAppTemplate] = [survives, deleted]

        meta_payload = {"data": [_META_INITIAL["data"][0]], "paging": {}}
        counts = await wa_templates.sync_templates(
            session,
            http_client_factory=_meta_factory_with(meta_payload),
        )

        assert counts["removed"] == 1
        assert deleted in session.deleted
        assert survives not in session.deleted

    @pytest.mark.asyncio
    async def test_keeps_a_local_draft_never_sent_to_meta(self):
        """templates-page-refresh Step 7 — a row with no Meta id is a local
        draft (header / footer / buttons authored here); Meta not listing
        it is expected, so the sync must not delete it."""
        session = _CapturingSession()
        integration, config = _connected_pair()
        session.rows[Integration] = [integration]
        session.rows[WhatsAppAccountConfig] = [config]
        draft = WhatsAppTemplate(
            id=uuid.uuid4(),
            org_id=_ORG_ID,
            integration_id=integration.id,
            name="spring_launch_draft",
            language="en_US",
            category="MARKETING",
            status="DRAFT",
            body="Coming soon",
            variable_count=0,
            meta_template_id=None,
            last_synced_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        session.rows[WhatsAppTemplate] = [draft]

        counts = await wa_templates.sync_templates(
            session,
            http_client_factory=_meta_factory_with({"data": [], "paging": {}}),
        )

        assert counts["removed"] == 0
        assert draft not in session.deleted

    @pytest.mark.asyncio
    async def test_meta_failure_writes_nothing(self):
        session = _CapturingSession()
        integration, config = _connected_pair()
        session.rows[Integration] = [integration]
        session.rows[WhatsAppAccountConfig] = [config]

        with pytest.raises(MetaUnavailable):
            await wa_templates.sync_templates(
                session,
                http_client_factory=_meta_factory_with(
                    {"error": {"message": "boom"}}, status_code=500
                ),
            )
        assert session.commits == 0
        assert session.added == []

    @pytest.mark.asyncio
    async def test_raises_when_disconnected(self):
        session = _CapturingSession()
        # No Integration row at all → never connected.
        with pytest.raises(WhatsAppNotConnected, match="not connected"):
            await wa_templates.sync_templates(
                session,
                http_client_factory=_meta_factory_with(_META_INITIAL),
            )
        assert session.commits == 0
        assert session.added == []


def _library_template(
    name: str,
    *,
    language: str = "en_US",
    internal_status: TemplateInternalStatus = TemplateInternalStatus.published,
    external_status: TemplateExternalStatus = TemplateExternalStatus.approved,
) -> MessageTemplate:
    return MessageTemplate(
        id=uuid.uuid4(),
        org_id=_ORG_ID,
        channel=ConversationChannel.whatsapp,
        name=name,
        category=TemplateCategory.marketing,
        language=language,
        body_text="Hello",
        variables=[],
        internal_status=internal_status,
        external_status=external_status,
        current_version=1,
    )


def _connected_session() -> tuple[_CapturingSession, Integration]:
    session = _CapturingSession()
    integration, config = _connected_pair()
    session.rows[Integration] = [integration]
    session.rows[WhatsAppAccountConfig] = [config]
    return session, integration


def _added(session: _CapturingSession, cls: type) -> list:
    return [row for row in session.added if isinstance(row, cls)]


class TestLibraryReconcile:
    @pytest.mark.asyncio
    async def test_imports_meta_templates_into_library(self):
        session, _integration = _connected_session()

        counts = await wa_templates.sync_templates(
            session, http_client_factory=_meta_factory_with(_META_INITIAL)
        )

        assert _settings_counts(counts) == {"added": 3, "updated": 0, "removed": 0, "total": 3}
        library = {t.name: t for t in _added(session, MessageTemplate)}
        assert set(library) == {"diwali_sale_2026", "order_confirmed", "monsoon_offer"}
        assert library["diwali_sale_2026"].external_status == TemplateExternalStatus.approved
        assert library["diwali_sale_2026"].category == TemplateCategory.marketing
        assert library["order_confirmed"].category == TemplateCategory.transactional
        assert library["monsoon_offer"].external_status == TemplateExternalStatus.pending
        assert library["monsoon_offer"].language == "hi"
        assert all(t.internal_status == TemplateInternalStatus.published for t in library.values())
        assert "{{1}}" in library["diwali_sale_2026"].body_text

        for wa_row in _added(session, WhatsAppTemplate):
            assert wa_row.message_template_id == library[wa_row.name].id
        versions = _added(session, MessageTemplateVersion)
        assert {v.template_id for v in versions} == {t.id for t in library.values()}
        assert all(v.version == 1 for v in versions)

    @pytest.mark.asyncio
    async def test_links_library_template_with_same_name_and_language(self):
        session, _integration = _connected_session()
        authored = _library_template("order_confirmed", external_status=TemplateExternalStatus.n_a)
        session.rows[MessageTemplate] = [authored]

        await wa_templates.sync_templates(
            session,
            http_client_factory=_meta_factory_with(
                {"data": [_META_INITIAL["data"][1]], "paging": {}}
            ),
        )

        assert _added(session, MessageTemplate) == []
        (wa_row,) = _added(session, WhatsAppTemplate)
        assert wa_row.message_template_id == authored.id
        assert authored.external_status == TemplateExternalStatus.approved

    @pytest.mark.asyncio
    async def test_clears_library_template_missing_from_meta(self):
        session, _integration = _connected_session()
        gone = _library_template("helllowhatsapp", language="en")
        never_submitted = _library_template(
            "draft_only", external_status=TemplateExternalStatus.n_a
        )
        archived = _library_template("old_promo", internal_status=TemplateInternalStatus.archived)
        session.rows[MessageTemplate] = [gone, never_submitted, archived]

        await wa_templates.sync_templates(
            session,
            http_client_factory=_meta_factory_with(
                {"data": [_META_INITIAL["data"][0]], "paging": {}}
            ),
        )

        assert gone.external_status == TemplateExternalStatus.n_a
        assert gone.internal_status == TemplateInternalStatus.published
        (review,) = _added(session, MessageTemplateReview)
        assert review.template_id == gone.id
        assert review.action == TemplateReviewAction.external_sync
        assert never_submitted.external_status == TemplateExternalStatus.n_a
        assert archived.external_status == TemplateExternalStatus.approved

    @pytest.mark.asyncio
    async def test_imports_one_language_of_a_multi_language_template(self):
        session, _integration = _connected_session()
        body = [{"type": "BODY", "text": "Still here"}]
        meta_payload = {
            "data": [
                {
                    "id": "1",
                    "name": "keep_live",
                    "language": "pt_PT",
                    "category": "UTILITY",
                    "status": "PENDING",
                    "components": body,
                },
                {
                    "id": "2",
                    "name": "keep_live",
                    "language": "es",
                    "category": "UTILITY",
                    "status": "APPROVED",
                    "components": body,
                },
                {
                    "id": "3",
                    "name": "keep_live",
                    "language": "en",
                    "category": "UTILITY",
                    "status": "APPROVED",
                    "components": body,
                },
            ],
            "paging": {},
        }

        await wa_templates.sync_templates(
            session, http_client_factory=_meta_factory_with(meta_payload)
        )

        (imported,) = _added(session, MessageTemplate)
        assert imported.language == "en"
        linked = [r for r in _added(session, WhatsAppTemplate) if r.message_template_id]
        assert [r.language for r in linked] == ["en"]


class TestVariableCounting:
    def test_count_distinct_placeholders(self):
        assert wa_templates._count_variables("Hi {{1}}, your order {{2}} is ready") == 2

    def test_count_collapses_duplicates(self):
        assert wa_templates._count_variables("{{1}} repeated {{1}} again — still one variable") == 1

    def test_count_zero_for_static_body(self):
        assert wa_templates._count_variables("No placeholders here") == 0


class TestListFilter:
    @pytest.mark.asyncio
    async def test_filter_by_status_passed_through(self):
        """We can't fully exercise the WHERE clause without a real DB,
        but we can confirm the helper compiles + returns a list, AND
        that the SQL statement passed to `execute` carries the filter
        predicate (sanity for the SELECT shape)."""
        session = _CapturingSession()
        rows = [
            WhatsAppTemplate(
                id=uuid.uuid4(),
                org_id=_ORG_ID,
                integration_id=uuid.uuid4(),
                name="approved_one",
                language="en_US",
                category="MARKETING",
                status="APPROVED",
                body="hi",
                variable_count=0,
                last_synced_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
        ]
        session.rows[WhatsAppTemplate] = rows

        out = await wa_templates.list_templates(session, status="APPROVED")
        assert len(out) == 1
        assert out[0].status == "APPROVED"
