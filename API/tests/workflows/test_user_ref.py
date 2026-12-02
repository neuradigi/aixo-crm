"""One way to say "which user" (`tasks/workflow-builder-contract` step 11, D12):
the run's lead owner / contact owner, the workflow's creator or a picked person —
read live, always an active member of the run's org, never a silent fallback —
used by Create task, Create appointment and Notify user."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

import pytest
from sqlalchemy import select
from sqlalchemy import text as sql_text

from src.app.core.appointments.models import Appointment
from src.app.core.leads.models import Lead, LeadStatus
from src.app.core.tasks.models import Task
from src.app.core.workflows.actions import records
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.models import Workflow, WorkflowStatus
from src.app.core.workflows.recipients import resolve_user_ref
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowGraph
from src.app.shared.context import RequestContext, reset_context, set_context
from tests.test_conversation_assignee_scope import _make_member, _make_org

pytestmark = pytest.mark.asyncio


@dataclass
class _Run:
    org_id: uuid.UUID
    workflow_id: uuid.UUID = field(default_factory=uuid.uuid4)
    contact_id: uuid.UUID | None = None
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    entity_type: str | None = None
    entity_id: uuid.UUID | None = None
    created_by_user_id: uuid.UUID | None = None


async def _contact(test_db, *, org_id, owner: uuid.UUID | None = None) -> uuid.UUID:
    contact_id = uuid.uuid4()
    await test_db.execute(
        sql_text(
            "INSERT INTO tbl_contacts (id, org_id, full_name, assigned_to_id) "
            "VALUES (:id, :org_id, 'Asha', :owner)"
        ),
        {"id": str(contact_id), "org_id": str(org_id), "owner": str(owner) if owner else None},
    )
    await test_db.commit()
    return contact_id


async def _lead(test_db, *, org_id, contact_id, owner: uuid.UUID | None) -> uuid.UUID:
    lead = Lead(
        org_id=org_id,
        contact_id=contact_id,
        status=LeadStatus.active,
        pipeline_stage="new",
        source="manual",
        assigned_to_id=owner,
    )
    test_db.add(lead)
    await test_db.commit()
    return lead.id


async def _resolve(test_db, run: _Run, ref: dict, payload: dict | None = None):
    token = set_context(RequestContext(org_id=run.org_id))
    try:
        return await resolve_user_ref(
            test_db, run=run, ref=ref, context={"trigger_payload": payload or {}}
        )
    finally:
        reset_context(token)


# --- resolving -------------------------------------------------------------------


async def test_each_kind_resolves_to_a_member(test_db):
    org_id, role_id = await _make_org()
    owner = await _make_member(org_id, role_id)
    contact_id = await _contact(test_db, org_id=org_id, owner=owner)
    lead_id = await _lead(test_db, org_id=org_id, contact_id=contact_id, owner=owner)
    workflow = Workflow(
        org_id=org_id,
        name=f"W-{uuid.uuid4().hex[:6]}",
        status=WorkflowStatus.draft,
        current_version=1,
        graph={"nodes": [], "edges": []},
        created_by_user_id=owner,
    )
    test_db.add(workflow)
    await test_db.commit()
    run = _Run(org_id=org_id, workflow_id=workflow.id, contact_id=contact_id)

    for ref, payload in (
        ({"kind": "user", "user_id": str(owner)}, None),
        ({"kind": "lead_owner"}, {"lead_id": str(lead_id)}),
        ({"kind": "contact_owner"}, None),
        ({"kind": "workflow_creator"}, None),
    ):
        assert await _resolve(test_db, run, ref, payload) == (owner, None), ref


async def test_nobody_is_picked_when_there_is_no_one_to_pick(test_db):
    org_id, role_id = await _make_org()
    other_org, other_role = await _make_org()
    outsider = await _make_member(other_org, other_role)
    contact_id = await _contact(test_db, org_id=org_id)
    lead_id = await _lead(test_db, org_id=org_id, contact_id=contact_id, owner=None)
    run = _Run(org_id=org_id, contact_id=contact_id)

    cases = [
        ({"kind": "user", "user_id": str(outsider)}, None, "not_an_active_member"),
        ({"kind": "lead_owner"}, None, "no_lead"),
        ({"kind": "lead_owner"}, {"lead_id": str(lead_id)}, "lead_has_no_owner"),
        ({"kind": "contact_owner"}, None, "contact_has_no_owner"),
        (None, None, "no_user_picked"),
    ]
    for ref, payload, reason in cases:
        assert await _resolve(test_db, run, ref, payload) == (None, reason), ref


# --- the steps ---------------------------------------------------------------------


async def test_a_task_for_the_lead_owner_is_assigned_and_linked(test_db):
    org_id, role_id = await _make_org()
    owner = await _make_member(org_id, role_id)
    contact_id = await _contact(test_db, org_id=org_id)
    lead_id = await _lead(test_db, org_id=org_id, contact_id=contact_id, owner=owner)
    run = _Run(org_id=org_id, contact_id=contact_id, entity_type="lead", entity_id=lead_id)
    node = {
        "config": {
            "title": "Call back",
            "assignee": {"kind": "lead_owner"},
            "related_to": "lead",
        }
    }
    token = set_context(RequestContext(org_id=org_id))
    try:
        result = await records._create_task(
            test_db, run=run, step_run=None, node=node, context={"trigger_payload": {}}
        )
        task = (
            await test_db.execute(
                select(Task).where(Task.id == uuid.UUID(result.output["task_id"]))
            )
        ).scalar_one()
    finally:
        reset_context(token)

    assert task.assigned_to_id == owner
    assert (task.related_entity_type, task.related_entity_id) == ("lead", lead_id)


async def test_an_appointment_with_a_picked_person_is_booked(test_db):
    org_id, role_id = await _make_org()
    person = await _make_member(org_id, role_id)
    contact_id = await _contact(test_db, org_id=org_id)
    run = _Run(org_id=org_id, contact_id=contact_id)
    node = {
        "config": {
            "title": "Site visit",
            "assignee": {"kind": "user", "user_id": str(person)},
            "start_in_hours": 2,
            "duration_min": 45,
        }
    }
    token = set_context(RequestContext(org_id=org_id))
    try:
        result = await records._create_appointment(
            test_db, run=run, step_run=None, node=node, context={"trigger_payload": {}}
        )
        appointment = (
            await test_db.execute(
                select(Appointment).where(
                    Appointment.id == uuid.UUID(result.output["appointment_id"])
                )
            )
        ).scalar_one()
    finally:
        reset_context(token)

    assert appointment.assigned_to_id == person
    assert appointment.duration_min == 45


async def test_an_appointment_without_anyone_is_skipped_with_the_reason():
    run = _Run(org_id=uuid.uuid4(), contact_id=uuid.uuid4())

    result = await records._create_appointment(
        None, run=run, step_run=None, node={"config": {"title": "X"}}, context={}
    )

    assert result.output["reason"] == "no_user_picked"


# --- the step contracts -----------------------------------------------------------


def _one_step(step: str, config: dict) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(id="t1", type="trigger", config={"event_type": "lead.created"}),
            GraphNode(id="s1", type=step, config=config),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="s1")],
    )


def test_the_steps_go_live_once_complete():
    records.register()
    from src.app.core.workflows.actions import flow_control

    flow_control.register()
    lead_owner = {"kind": "lead_owner"}
    validate_graph(_one_step("record.create_task", {"title": "T"}), live=True)
    validate_graph(
        _one_step("record.create_appointment", {"title": "A", "assignee": lead_owner}), live=True
    )
    validate_graph(
        _one_step("flow_control.notify_user", {"recipient": lead_owner, "title": "N"}), live=True
    )

    for step in ("record.create_appointment", "flow_control.notify_user"):
        validate_graph(_one_step(step, {}))
        with pytest.raises(InvalidGraph):
            validate_graph(_one_step(step, {}), live=True)


@pytest.mark.parametrize(
    "config",
    [
        {"title": "T", "assignee": "lead.owner"},
        {"title": "T", "assignee": {"kind": "user"}},
        {"title": "T", "assignee_user_id": str(uuid.uuid4())},
    ],
)
def test_old_or_half_picked_users_are_refused(config):
    records.register()
    with pytest.raises(InvalidGraph):
        validate_graph(_one_step("record.create_task", config))
