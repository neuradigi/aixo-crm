"""Send steps (`tasks/workflow-builder-contract` step 14, D13): email,
WhatsApp and SMS steps save the keys the engine reads, and their template
must be one the step can send — the step's channel, published, turned on
(WhatsApp: Meta-approved) — when the workflow goes live and again on every
send."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest

from src.app.core.conversations.models import ConversationChannel
from src.app.core.templates.models import (
    MessageTemplate,
    TemplateExternalStatus,
    TemplateInternalStatus,
)
from src.app.core.workflows.actions import send as send_module
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.graph_service import validate_graph_with_db
from src.app.core.workflows.recipients import resolve as resolve_recipient
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowGraph
from tests.test_conversation_assignee_scope import _make_org

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _send_actions():
    send_module.register()


@dataclass
class _Run:
    org_id: uuid.UUID


def _graph(node_type: str, config: dict) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(id="t1", type="trigger", config={"event_type": "lead.created"}),
            GraphNode(id="n1", type=node_type, config=config),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="n1")],
    )


async def _template(
    test_db,
    org_id: uuid.UUID,
    channel: ConversationChannel,
    *,
    status: TemplateInternalStatus = TemplateInternalStatus.published,
    active: bool = True,
    external: TemplateExternalStatus = TemplateExternalStatus.n_a,
    body: str = "Hi {{contact.full_name}}",
) -> uuid.UUID:
    template = MessageTemplate(
        org_id=org_id,
        channel=channel,
        name=f"tpl-{uuid.uuid4().hex[:6]}",
        body_text=body,
        internal_status=status,
        is_active=active,
        external_status=external,
    )
    test_db.add(template)
    await test_db.commit()
    return template.id


# --- the step's settings (no DB) --------------------------------------------------

_ID = str(uuid.uuid4())


@pytest.mark.parametrize(
    ("node_type", "config"),
    [
        ("send.email", {"template_id": _ID, "recipient": "contact.phone"}),
        ("send.email", {"template_id": _ID, "recipient": "custom"}),
        ("send.email", {"template_id": _ID, "recipient": {"kind": "custom", "path": "u.email"}}),
        ("send.email", {"template_id": _ID, "recipient": "contact.email", "track_opens": True}),
        ("send.sms", {"template_id": _ID, "recipient": "contact.email"}),
        ("send.whatsapp", {"template_id": "{{trigger_payload.template}}"}),
        ("send.whatsapp", {"template_id": _ID, "variables": {"name": "{{contact.full_name}}"}}),
        ("send.whatsapp", {"template_id": _ID, "variables": {"0": "x"}}),
        ("send.whatsapp", {"template_id": _ID, "fallbacks": {"first": "there"}}),
        ("send.sms", {"template_id": _ID, "variables": {"1": "x"}}),
    ],
)
async def test_send_settings_the_engine_doesnt_read_are_refused(node_type, config):
    with pytest.raises(InvalidGraph):
        validate_graph(_graph(node_type, config))


async def test_a_send_step_needs_a_recipient_to_go_live():
    half = {"template_id": _ID}
    validate_graph(_graph("send.sms", half))
    with pytest.raises(InvalidGraph):
        validate_graph(_graph("send.sms", half), live=True)


# --- going live: the template can go out on the step's channel -------------------


async def test_going_live_needs_a_template_the_step_can_send(test_db):
    org_id, _ = await _make_org()
    sms = await _template(test_db, org_id, ConversationChannel.sms)
    email = await _template(test_db, org_id, ConversationChannel.email)
    draft = await _template(
        test_db, org_id, ConversationChannel.sms, status=TemplateInternalStatus.draft
    )
    off = await _template(test_db, org_id, ConversationChannel.sms, active=False)
    pending = await _template(
        test_db,
        org_id,
        ConversationChannel.whatsapp,
        external=TemplateExternalStatus.pending,
    )

    async def go_live(node_type: str, template_id: uuid.UUID) -> None:
        config = {"template_id": str(template_id), "recipient": "contact.phone"}
        graph = _graph(node_type, config)
        await validate_graph_with_db(test_db, org_id=org_id, graph=graph, live=True)

    await go_live("send.sms", sms)
    for node_type, template_id, problem in [
        ("send.sms", email, "another channel"),
        ("send.sms", draft, "isn't published or is turned off"),
        ("send.sms", off, "isn't published or is turned off"),
        ("send.whatsapp", pending, "isn't approved"),
    ]:
        with pytest.raises(InvalidGraph) as exc:
            await go_live(node_type, template_id)
        assert problem in exc.value.reason


async def test_a_whatsapp_template_with_numbered_slots_goes_live_once_each_has_a_value(test_db):
    org_id, _ = await _make_org()
    approved = TemplateExternalStatus.approved
    numbered = await _template(
        test_db, org_id, ConversationChannel.whatsapp, external=approved, body="Hi {{1}}, {{2}}"
    )
    lead_var = await _template(
        test_db, org_id, ConversationChannel.whatsapp, external=approved, body="{{lead.status}}"
    )

    async def go_live(template_id: uuid.UUID, variables: dict | None = None) -> None:
        config = {"template_id": str(template_id), "recipient": "contact.phone"}
        if variables is not None:
            config["variables"] = variables
        graph = _graph("send.whatsapp", config)
        await validate_graph_with_db(test_db, org_id=org_id, graph=graph, live=True)

    await go_live(numbered, {"1": "{{contact.first_name}}", "2": "see you soon"})
    await go_live(lead_var)
    for variables in (None, {"1": "{{contact.first_name}}"}, {"1": "x", "2": "  "}):
        with pytest.raises(InvalidGraph) as exc:
            await go_live(numbered, variables)
        assert "variables: give every {{n}} in the template a value" in exc.value.reason


# --- sending: re-checked every time ------------------------------------------------


async def test_a_send_skips_a_template_that_cant_go_out_any_more(test_db):
    org_id, _ = await _make_org()
    sms = await _template(test_db, org_id, ConversationChannel.sms)
    archived = await _template(
        test_db, org_id, ConversationChannel.sms, status=TemplateInternalStatus.archived
    )

    async def check(template_id: uuid.UUID, channel: str):
        node = {"config": {"template_id": str(template_id)}}
        return await send_module._sendable_template(
            test_db, run=_Run(org_id), node=node, channel=channel
        )

    template, skip = await check(sms, "sms")
    assert (template.id, skip) == (sms, None)
    assert (await check(archived, "sms"))[1] == "template_unavailable"
    assert (await check(sms, "email"))[1] == "template_wrong_channel"


async def test_a_custom_recipient_can_be_a_phone_number():
    node = {"config": {"recipient": "custom", "recipient_custom": "+919876543210"}}
    found = await resolve_recipient(
        "custom", None, run=_Run(uuid.uuid4()), node=node, context={"trigger_payload": {}}
    )
    assert found == "+919876543210"
