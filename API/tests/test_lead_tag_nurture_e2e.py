"""End to end — the client's Website Development scenario (lead-tag-nurture).

1. Rahul submits the Meta lead form and picks "Website Development"
   (Meta sends the option key ``website_development``).
2. The form's tag rules tag him *Website Development* + *Meta Campaign*
   before the lead exists.
3. "Lead tagged: Website Development" starts the website nurture; the
   generic "Lead created" nurture (filtered on "Tags given with this lead
   is empty") does not.
4. The nurture's WhatsApp step sends through his conversation, then the
   run waits a day.
5. The lead is won → the run ends ("Goal: lead won") and the queued
   follow-up never sends, even once its time comes.

Real database, real event bus, real engine. Only the outside world is
faked: Meta's Graph API and the WhatsApp send.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import select, update

from src.app.core.contacts.models import Contact
from src.app.core.conversations import service as conversations_service
from src.app.core.events.event_catalog import LEAD_CREATED, LEAD_TAGGED
from src.app.core.integrations.meta import tasks as meta_tasks
from src.app.core.integrations.models import IntegrationSubscription
from src.app.core.leads.models import Lead, LeadStatus
from src.app.core.workflows import actions as workflow_actions
from src.app.core.workflows import engine
from src.app.core.workflows.actions import _clear_registry_for_tests, _register_builtins
from src.app.core.workflows.actions import flow_control as flow_control_module
from src.app.core.workflows.actions import send as send_module
from src.app.core.workflows.models import (
    Workflow,
    WorkflowReEnrollmentRule,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStatus,
)
from src.app.core.workflows.trigger_handlers import register_subscribers
from src.app.shared.context import RequestContext, reset_context, set_context
from tests.test_leads_log_update import _grant, _login, _seed_pipeline_and_contact

pytestmark = pytest.mark.asyncio

_INTEGRATION_ID = uuid.uuid4()


class _Graph:
    """Meta's Graph API: the lead's answers and ad details."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def get(self, url, *, params=None):
        self.calls.append({"url": url, "params": params})
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "field_data": [
                    {"name": "full_name", "values": ["Rahul"]},
                    {"name": "phone_number", "values": ["+919876543210"]},
                    {"name": "email", "values": ["rahul@example.com"]},
                    {"name": "which_service", "values": ["website_development"]},
                ],
                "campaign_id": "camp-9",
                "campaign_name": "Website Development Campaign",
            },
        )


@pytest.fixture
def world(monkeypatch):
    """Test DB everywhere; Celery and the WhatsApp provider faked."""
    from src.app.shared import db as shared_db
    from tests.conftest import TestSession

    monkeypatch.setattr(shared_db, "async_session", TestSession)
    monkeypatch.setattr(meta_tasks, "async_session", TestSession)
    monkeypatch.setattr(meta_tasks, "META_GRAPH_API_VERSION", "v19.0")
    register_subscribers()

    saved_actions = dict(workflow_actions._specs)
    _clear_registry_for_tests()
    _register_builtins()
    send_module.register()
    flow_control_module.register()

    sent: list[dict[str, Any]] = []

    async def _template(*_a, **_k):
        return SimpleNamespace(id=uuid.uuid4(), body_text="Hi", subject=None), None

    async def _open_gate(*_a, **_k):
        return None

    async def _start(_session, *, channel, contact_id):
        return SimpleNamespace(id=uuid.uuid4())

    async def _send(_session, **kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id=uuid.uuid4(), channel_message_id="wamid.1", text="Hi Rahul")

    monkeypatch.setattr(send_module, "_sendable_template", _template)
    monkeypatch.setattr(send_module, "_gate_or_skip", _open_gate)
    monkeypatch.setattr(conversations_service, "start_conversation", _start)
    monkeypatch.setattr(conversations_service, "send_template_message", _send)
    with patch.object(engine, "_schedule_process_step"):
        yield sent
    # Put the shared registry back exactly as it was for later tests.
    workflow_actions._specs.clear()
    workflow_actions._specs.update(saved_actions)


def _nurture_graph() -> dict:
    return {
        "nodes": [
            {
                "id": "t1",
                "type": "trigger.lead_tagged",
                "config": {
                    "event_type": LEAD_TAGGED,
                    "conditions": {
                        "all": [{"path": "tag", "op": "in", "value": ["Website Development"]}]
                    },
                },
            },
            {
                "id": "wa1",
                "type": "send.whatsapp",
                "config": {"template_id": str(uuid.uuid4()), "recipient": "contact.phone"},
            },
            {
                "id": "w1",
                "type": "flow_control.wait",
                "config": {"amount": 1, "unit": "days", "delay_seconds": 86400},
            },
            {
                "id": "wa2",
                "type": "send.whatsapp",
                "config": {"template_id": str(uuid.uuid4()), "recipient": "contact.phone"},
            },
            {"id": "end", "type": "flow.end", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "t1", "target": "wa1"},
            {"id": "e2", "source": "wa1", "target": "w1"},
            {"id": "e3", "source": "w1", "target": "wa2"},
            {"id": "e4", "source": "wa2", "target": "end"},
        ],
    }


def _generic_graph() -> dict:
    return {
        "nodes": [
            {
                "id": "t1",
                "type": "trigger.lead_created",
                "config": {
                    "event_type": LEAD_CREATED,
                    "conditions": {"all": [{"path": "lead_tags", "op": "is_empty"}]},
                },
            },
            {"id": "end", "type": "flow.end", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "t1", "target": "end"}],
    }


async def _add_workflow(org_id, *, name, graph, event_type, stop_rules) -> uuid.UUID:
    from tests.conftest import TestSession

    token = set_context(RequestContext(org_id=org_id))
    try:
        async with TestSession() as session:
            wf = Workflow(
                org_id=org_id,
                name=name,
                status=WorkflowStatus.active,
                current_version=1,
                graph=graph,
                enabled_event_types=[event_type],
                re_enrollment_rule=WorkflowReEnrollmentRule.once,
                stop_rules=stop_rules,
            )
            session.add(wf)
            await session.commit()
            return wf.id
    finally:
        reset_context(token)


async def _read(org_id, stmt):
    from tests.conftest import TestSession

    token = set_context(RequestContext(org_id=org_id))
    try:
        async with TestSession() as session:
            return (await session.execute(stmt)).scalars().all()
    finally:
        reset_context(token)


def _subscription(org_id) -> IntegrationSubscription:
    return IntegrationSubscription(
        id=uuid.uuid4(),
        org_id=org_id,
        integration_id=_INTEGRATION_ID,
        external_form_id="F-web",
        field_mapping={
            "full_name": "contact.full_name",
            "phone_number": "contact.phone",
            "email": "contact.email",
        },
        enabled=True,
        tag_rules={
            "fixed": ["Meta Campaign"],
            "answers": [
                {
                    "question_key": "which_service",
                    "mode": "choice",
                    "choices": [
                        {"answer": "Website Development", "tags": []},
                        {"answer": "Video Editing", "tags": []},
                    ],
                }
            ],
        },
    )


async def test_website_lead_from_meta_is_nurtured_until_won(
    layered_client, seeded_admin, world, monkeypatch
):
    org_id = seeded_admin["org"].id
    # users.read: an org-wide view, so the admin can move a round-robin lead.
    await _grant(seeded_admin["role"].id, "leads.read", "leads.write", "users.read")
    await _seed_pipeline_and_contact(org_id)
    website = await _add_workflow(
        org_id,
        name="Website Development Lead Nurture",
        graph=_nurture_graph(),
        event_type=LEAD_TAGGED,
        stop_rules=["lead_won", "lead_lost"],
    )
    generic = await _add_workflow(
        org_id,
        name="New Lead Nurture",
        graph=_generic_graph(),
        event_type=LEAD_CREATED,
        stop_rules=["lead_won", "lead_lost"],
    )

    async def _page(*_a, **_k):
        return org_id, _INTEGRATION_ID, "page-token"

    async def _form(*_a, **_k):
        return _subscription(org_id)

    monkeypatch.setattr(meta_tasks, "_load_page_token_unscoped", _page)
    monkeypatch.setattr(meta_tasks, "find_subscription", _form)

    # 1-2. Meta delivers the lead; tags land before the lead exists.
    result = await meta_tasks.process_meta_lead_async(
        payload={"leadgen_id": "L-rahul", "form_id": "F-web", "page_id": "page-1"},
        http_client=_Graph(),
    )
    assert result["status"] == "created", result
    [lead] = await _read(
        org_id, select(Lead).where(Lead.org_id == org_id, Lead.source == "meta_ads")
    )
    [contact] = await _read(org_id, select(Contact).where(Contact.id == lead.contact_id))
    assert contact.full_name == "Rahul"
    assert set(contact.tags) == {"Meta Campaign", "Website Development"}
    assert lead.attribution["campaign_name"] == "Website Development Campaign"

    # 3. Only the website nurture started, and its run is about this lead.
    [run] = await _read(org_id, select(WorkflowRun).where(WorkflowRun.workflow_id == website))
    assert (run.entity_type, run.entity_id) == ("lead", lead.id)
    assert await _read(org_id, select(WorkflowRun).where(WorkflowRun.workflow_id == generic)) == []

    # 4. Trigger → WhatsApp send (through his conversation) → park on the wait.
    await engine.process_step(run.id)
    await engine.process_step(run.id)
    assert len(world) == 1
    assert world[0]["user_id"] is None
    assert world[0]["extra_payload"]["workflow_run_id"] == str(run.id)
    [run] = await _read(org_id, select(WorkflowRun).where(WorkflowRun.id == run.id))
    assert run.status == WorkflowRunStatus.pending
    assert run.current_node_id == "w1"
    assert run.next_step_at > datetime.now(UTC) + timedelta(hours=23)

    # 5. Won → the nurture ends; the follow-up never goes out.
    token = await _login(
        layered_client,
        org_slug=seeded_admin["org"].slug,
        email=seeded_admin["user"].email,
        password=seeded_admin["password"],
    )
    won = await layered_client.post(
        f"/api/v1/leads/{lead.id}/move-stage",
        json={"to_stage": "won"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert won.status_code == 200, won.text
    [lead] = await _read(org_id, select(Lead).where(Lead.id == lead.id))
    assert lead.status == LeadStatus.won
    [run] = await _read(org_id, select(WorkflowRun).where(WorkflowRun.id == run.id))
    assert run.status == WorkflowRunStatus.completed
    assert run.end_reason == "stop:lead_won"

    # Even if the wait's time comes, the ended run never sends again.
    from tests.conftest import TestSession

    async with TestSession() as session:
        await session.execute(
            update(WorkflowRun)
            .where(WorkflowRun.id == run.id)
            .values(next_step_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        await session.commit()
    await engine.process_step(run.id)
    assert len(world) == 1
