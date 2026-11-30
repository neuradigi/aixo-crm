"""templates-page-refresh Step 2 — the merged ``display_status`` and the
list / counts filters behind the library's status tabs + channel chips.

Runs against the real test DB (``test_db``) so the SQL side of
``MessageTemplate.display_status`` is evaluated by Postgres, not mocked.
No request context is set: every call passes ``org_id`` explicitly, so
the explicit tenant filters are what's under test.
"""

from __future__ import annotations

import itertools
import uuid

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import event, select
from sqlalchemy import text as sql_text

from src.app.core.conversations.models import ConversationChannel
from src.app.core.integrations.whatsapp.models import WhatsAppTemplate
from src.app.core.templates import service as templates_service
from src.app.core.templates.models import (
    MessageTemplate,
    TemplateDisplayStatus,
    TemplateExternalStatus,
    TemplateInternalStatus,
)
from src.app.core.templates.schemas import TemplateCreate, TemplateUpdate
from tests.conftest import test_engine

pytestmark = pytest.mark.asyncio

_WA = ConversationChannel.whatsapp
_EMAIL = ConversationChannel.email
_SMS = ConversationChannel.sms


def _rule_table(
    channel: ConversationChannel,
    internal: TemplateInternalStatus,
    external: TemplateExternalStatus,
) -> TemplateDisplayStatus:
    """README Decision 2, row by row — first matching rule wins."""
    if internal == TemplateInternalStatus.archived:
        return TemplateDisplayStatus.archived
    if external == TemplateExternalStatus.rejected:
        return TemplateDisplayStatus.rejected
    if external == TemplateExternalStatus.paused:
        return TemplateDisplayStatus.paused
    if external == TemplateExternalStatus.pending:
        return TemplateDisplayStatus.pending
    if internal == TemplateInternalStatus.in_review:
        return TemplateDisplayStatus.in_review
    if internal in (TemplateInternalStatus.draft, TemplateInternalStatus.approved):
        return TemplateDisplayStatus.draft
    if channel == _WA and external == TemplateExternalStatus.n_a:
        return TemplateDisplayStatus.not_submitted
    return TemplateDisplayStatus.approved


# --- fixtures ---------------------------------------------------------


@pytest_asyncio.fixture
async def orgs(test_db):
    ids = {"a": uuid.uuid4(), "b": uuid.uuid4()}
    for key, org_id in ids.items():
        await test_db.execute(
            sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, :n, :s)"),
            {"id": str(org_id), "n": f"org-{key}", "s": f"org-{key}-{org_id.hex[:6]}"},
        )
    await test_db.commit()
    return ids


async def _add(
    test_db,
    org_id: uuid.UUID,
    name: str,
    *,
    channel: ConversationChannel = _EMAIL,
    internal: TemplateInternalStatus = TemplateInternalStatus.draft,
    external: TemplateExternalStatus = TemplateExternalStatus.n_a,
    body: str = "Hello",
) -> MessageTemplate:
    template = MessageTemplate(
        org_id=org_id,
        name=name,
        channel=channel,
        body_text=body,
        internal_status=internal,
        external_status=external,
    )
    test_db.add(template)
    await test_db.commit()
    return template


async def _add_wa_extension(
    test_db, *, org_id: uuid.UUID, template: MessageTemplate, header_type: str = "image"
) -> None:
    integration_id = uuid.uuid4()
    await test_db.execute(
        sql_text(
            "INSERT INTO tbl_integrations (id, org_id, provider, status) "
            "VALUES (:id, :org, 'whatsapp', 'connected')"
        ),
        {"id": str(integration_id), "org": str(org_id)},
    )
    test_db.add(
        WhatsAppTemplate(
            org_id=org_id,
            integration_id=integration_id,
            message_template_id=template.id,
            name=template.name,
            language="en",
            category="MARKETING",
            status="APPROVED",
            body=template.body_text,
            header_type=header_type,
            variable_count=0,
            rejection_reason="Too promotional",
        )
    )
    await test_db.commit()


class _QueryCounter:
    """Counts SQL statements sent to the test DB while active."""

    def __init__(self) -> None:
        self.count = 0

    def _on_execute(self, *_args) -> None:
        self.count += 1

    def __enter__(self) -> _QueryCounter:
        event.listen(test_engine.sync_engine, "before_cursor_execute", self._on_execute)
        return self

    def __exit__(self, *_exc) -> None:
        event.remove(test_engine.sync_engine, "before_cursor_execute", self._on_execute)


async def _names(test_db, org_id, **filters) -> set[str]:
    rows, _ = await templates_service.list_templates(test_db, org_id=org_id, limit=200, **filters)
    return {template.name for template, _ in rows}


# --- the rule table -----------------------------------------------------


async def test_every_combination_matches_the_rule_table_in_sql_and_python(test_db, orgs):
    combos = list(itertools.product((_WA, _EMAIL), TemplateInternalStatus, TemplateExternalStatus))
    for channel, internal, external in combos:
        await _add(
            test_db,
            orgs["a"],
            f"{channel.value}-{internal.value}-{external.value}",
            channel=channel,
            internal=internal,
            external=external,
        )

    sql_rows = (
        await test_db.execute(
            select(MessageTemplate.name, MessageTemplate.display_status).where(
                MessageTemplate.org_id == orgs["a"]
            )
        )
    ).all()
    assert len(sql_rows) == len(combos)
    in_sql = dict(sql_rows)

    templates = (
        (await test_db.execute(select(MessageTemplate).where(MessageTemplate.org_id == orgs["a"])))
        .scalars()
        .all()
    )
    for template in templates:
        expected = _rule_table(template.channel, template.internal_status, template.external_status)
        assert in_sql[template.name] == expected.value, template.name
        assert template.display_status == expected, template.name


async def test_named_cases_from_the_plan(test_db, orgs):
    cases = {
        "wa-published-n_a": (_WA, "published", "n_a", "not_submitted"),
        "email-published": (_EMAIL, "published", "n_a", "approved"),
        "wa-draft-pending": (_WA, "draft", "pending", "pending"),
        "wa-archived-rejected": (_WA, "archived", "rejected", "archived"),
        "email-legacy-approved": (_EMAIL, "approved", "n_a", "draft"),
    }
    for name, (channel, internal, external, _) in cases.items():
        await _add(
            test_db,
            orgs["a"],
            name,
            channel=channel,
            internal=TemplateInternalStatus(internal),
            external=TemplateExternalStatus(external),
        )
    rows, _ = await templates_service.list_templates(test_db, org_id=orgs["a"], limit=200)
    got = {template.name: template.display_status.value for template, _ in rows}
    assert got == {name: case[3] for name, case in cases.items()}


async def test_python_value_follows_a_change_without_reload(test_db, orgs):
    template = await _add(test_db, orgs["a"], "flip", internal=TemplateInternalStatus.in_review)
    assert template.display_status == TemplateDisplayStatus.in_review
    template.internal_status = TemplateInternalStatus.published
    assert template.display_status == TemplateDisplayStatus.approved


# --- list + counts filters ------------------------------------------------


async def test_list_filters_by_display_status(test_db, orgs):
    p, n = TemplateInternalStatus.published, TemplateExternalStatus
    await _add(test_db, orgs["a"], "wa-not-submitted", channel=_WA, internal=p)
    await _add(test_db, orgs["a"], "email-draft")
    await _add(test_db, orgs["a"], "wa-approved", channel=_WA, internal=p, external=n.approved)
    await _add(test_db, orgs["a"], "email-published", internal=p)
    await _add(test_db, orgs["a"], "wa-rejected", channel=_WA, external=n.rejected)

    drafts = await _names(
        test_db,
        orgs["a"],
        display_status=[TemplateDisplayStatus.draft, TemplateDisplayStatus.not_submitted],
    )
    assert drafts == {"wa-not-submitted", "email-draft"}
    approved = await _names(test_db, orgs["a"], display_status=[TemplateDisplayStatus.approved])
    assert approved == {"wa-approved", "email-published"}


async def test_counts_equal_list_totals_per_channel(test_db, orgs):
    p, approved = TemplateInternalStatus.published, TemplateExternalStatus.approved
    await _add(test_db, orgs["a"], "promo-email-live", internal=p)
    await _add(test_db, orgs["a"], "promo-email-draft")
    await _add(test_db, orgs["a"], "promo-wa-live", channel=_WA, internal=p, external=approved)
    await _add(test_db, orgs["a"], "promo-wa-unsent", channel=_WA, internal=p)
    await _add(test_db, orgs["a"], "promo-sms-live", channel=_SMS, internal=p)
    await _add(test_db, orgs["a"], "other-email-live", internal=p)
    await _add(test_db, orgs["b"], "promo-email-other-org", internal=p)

    status = [TemplateDisplayStatus.approved]
    counts = await templates_service.count_templates_by_channel(
        test_db, org_id=orgs["a"], display_status=status, q="PROMO"
    )
    assert counts == {"email": 1, "whatsapp": 1, "sms": 1}
    for channel in (_EMAIL, _WA, _SMS):
        _, total = await templates_service.list_templates(
            test_db, org_id=orgs["a"], channel=channel, display_status=status, q="promo"
        )
        assert counts.get(channel.value, 0) == total


async def test_without_new_params_list_and_counts_behave_as_before(test_db, orgs):
    await _add(test_db, orgs["a"], "live", internal=TemplateInternalStatus.published)
    await _add(test_db, orgs["a"], "gone", internal=TemplateInternalStatus.archived)
    await _add(test_db, orgs["a"], "preset", channel=ConversationChannel.ai_prompt)

    assert await _names(test_db, orgs["a"]) == {"live", "gone"}
    assert await templates_service.count_templates_by_channel(test_db, org_id=orgs["a"]) == {
        "email": 1
    }
    assert await templates_service.count_templates_by_channel(
        test_db, org_id=orgs["a"], include_archived=True
    ) == {"email": 2}


# --- WhatsApp extension on list rows ---------------------------------------


async def test_list_rows_carry_whatsapp_fields_with_no_extra_query(test_db, orgs):
    async def list_query_count() -> int:
        with _QueryCounter() as counter:
            await templates_service.list_templates(test_db, org_id=orgs["a"], limit=200)
        return counter.count

    first = await _add(test_db, orgs["a"], "wa-1", channel=_WA)
    await _add_wa_extension(test_db, org_id=orgs["a"], template=first)
    with_one = await list_query_count()

    for i in (2, 3, 4):
        extra = await _add(test_db, orgs["a"], f"wa-{i}", channel=_WA)
        await _add_wa_extension(test_db, org_id=orgs["a"], template=extra)
    assert await list_query_count() == with_one

    rows, _ = await templates_service.list_templates(test_db, org_id=orgs["a"], limit=200)
    assert len(rows) == 4
    for template, rejection_reason in rows:
        assert template.whatsapp.category == "MARKETING"
        assert template.whatsapp.header_type == "image"
        assert rejection_reason == "Too promotional"


async def test_whatsapp_row_of_another_org_never_joins(test_db, orgs):
    template = await _add(test_db, orgs["a"], "wa-a", channel=_WA)
    # A WA row in org B that points at org A's template id.
    await _add_wa_extension(test_db, org_id=orgs["b"], template=template)

    rows, _ = await templates_service.list_templates(test_db, org_id=orgs["a"])
    [(listed, rejection_reason)] = rows
    assert listed.id == template.id
    assert listed.whatsapp is None
    assert rejection_reason is None


# --- output only ---------------------------------------------------------


@pytest.mark.parametrize(
    "schema,payload",
    [
        (TemplateCreate, {"name": "x", "channel": "email", "body_text": "Hi"}),
        (TemplateUpdate, {"body_text": "Hi"}),
    ],
)
async def test_display_status_is_not_accepted_on_write(schema, payload):
    schema.model_validate(payload)
    with pytest.raises(ValidationError, match="display_status"):
        schema.model_validate(payload | {"display_status": "approved"})
