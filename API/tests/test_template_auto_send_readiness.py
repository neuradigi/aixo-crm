"""Auto-send readiness on the template API (tasks/update-status-refresh Step 2).

The email fill rule, and ``TemplateRead.auto_send_ready`` /
``auto_send_blocker`` filled on the template list (from the row the list
query already joins — no extra query) and on single reads. Database calls
are doubles.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from src.app.core.conversations.models import ConversationChannel
from src.app.core.templates import service as templates_service
from src.app.core.templates.models import TemplateExternalStatus, TemplateInternalStatus
from src.app.core.templates.render import unfillable_email_paths
from src.app.core.templates.schemas import TemplateCreate, TemplateRead, TemplateUpdate

ORG = uuid.uuid4()


def _template(channel=ConversationChannel.email, **overrides):
    values = dict(
        id=uuid.uuid4(),
        org_id=ORG,
        channel=channel,
        internal_status=TemplateInternalStatus.published,
        external_status=(
            TemplateExternalStatus.approved
            if channel == ConversationChannel.whatsapp
            else TemplateExternalStatus.n_a
        ),
        is_active=True,
        subject=None,
        body_text="Hello {{contact.full_name}}",
        body_html=None,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _wa_row(**overrides):
    values = dict(
        meta_components=None,
        body_components=None,
        header_type=None,
        header_text=None,
        footer_text=None,
        category="MARKETING",
        variable_count=0,
        rejection_reason=None,
        quality_score=None,
        quality_updated_at=None,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


# --- email fill rule ---------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "unfillable"),
    [
        ({"subject": "Invoice {{invoice.number}}"}, ["invoice.number"]),
        ({"body_text": "Your task: {{ task.title }}"}, ["task.title"]),
        ({"body_html": "<p>At {{appointment.location}}</p>"}, ["appointment.location"]),
        (
            {
                "subject": "Re {{lead.title}}",
                "body_text": "{{user.full_name}} / {{sender.name}} for {{org.name}}",
                "body_html": "<p>{{contact.custom_data.budget}} {{lead.custom_data.size}}</p>",
            },
            [],
        ),
    ],
)
def test_email_variables_outside_the_render_context_are_unfillable(fields, unfillable):
    assert unfillable_email_paths(_template(**fields)) == unfillable


# --- template list -----------------------------------------------------------


@pytest.mark.asyncio
async def test_list_attaches_readiness_from_the_joined_row_with_no_extra_query(monkeypatch):
    ready_wa = _template(ConversationChannel.whatsapp)
    numbered_wa = _template(ConversationChannel.whatsapp, body_text="Hi {{1}}")
    media_wa = _template(ConversationChannel.whatsapp)
    invoice_email = _template(subject="Invoice {{invoice.number}}")
    sms = _template(ConversationChannel.sms)
    rows = [
        (ready_wa, _wa_row(rejection_reason="old reason")),
        (numbered_wa, _wa_row()),
        (media_wa, _wa_row(meta_components=[{"type": "HEADER", "format": "IMAGE"}])),
        (invoice_email, None),
        (sms, None),
    ]
    calls = []

    async def list_templates(session, **kwargs):
        calls.append(kwargs)
        return rows, len(rows)

    monkeypatch.setattr(templates_service.data_access, "list_templates", list_templates)
    # No session: any query beyond the mocked list would fail.
    listed, total = await templates_service.list_templates(None, org_id=ORG)

    assert len(calls) == 1 and total == 5
    assert listed[0] == (ready_wa, "old reason")
    assert (ready_wa.auto_send_ready, ready_wa.auto_send_blocker) == (True, None)
    assert (numbered_wa.auto_send_ready, numbered_wa.auto_send_blocker) == (
        False,
        "template_needs_values",
    )
    assert media_wa.auto_send_ready is False
    assert invoice_email.auto_send_blocker == "template_needs_values"
    assert (sms.auto_send_ready, sms.auto_send_blocker) == (None, None)
    # A workflow step maps numbered slots itself; a media header still blocks it.
    assert numbered_wa.workflow_send_blocker is None
    assert media_wa.workflow_send_blocker == "template_needs_values"
    assert (invoice_email.workflow_send_blocker, sms.workflow_send_blocker) == (None, None)


# --- single read -------------------------------------------------------------


class _Session:
    def __init__(self, row):
        self.row = row
        self.queries = 0

    async def execute(self, _stmt):
        self.queries += 1
        return SimpleNamespace(scalar_one_or_none=lambda: self.row)


@pytest.mark.asyncio
async def test_single_read_attaches_readiness_alongside_the_whatsapp_extension():
    template = _template(ConversationChannel.whatsapp)
    session = _Session(_wa_row(header_type="VIDEO"))
    await templates_service._load_read_extras(session, template=template)
    assert session.queries == 1
    assert template.whatsapp is not None
    assert (template.auto_send_ready, template.auto_send_blocker) == (
        False,
        "template_needs_values",
    )


@pytest.mark.asyncio
async def test_single_read_of_an_email_template_needs_no_query():
    template = _template()
    session = _Session(None)
    await templates_service._load_read_extras(session, template=template)
    assert session.queries == 0
    assert (template.whatsapp, template.auto_send_ready) == (None, True)


def test_readiness_is_output_only():
    fields = {"auto_send_ready", "auto_send_blocker", "workflow_send_blocker"}
    assert fields <= set(TemplateRead.model_fields)
    for schema in (TemplateCreate, TemplateUpdate):
        assert not fields & set(schema.model_fields)
