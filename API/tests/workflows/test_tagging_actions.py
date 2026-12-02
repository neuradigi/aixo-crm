"""Pin tests for the Step-10 tagging action handlers."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy import text as sql_text

from src.app.core.contacts.groups.models import ContactGroup, ContactGroupMember
from src.app.core.contacts.models import Contact
from src.app.core.leads.models import Lead, LeadStatus
from src.app.core.workflows.actions import (
    _clear_registry_for_tests,
    _register_builtins,
)
from src.app.core.workflows.actions import (
    resolve as resolve_action,
)
from src.app.core.workflows.actions import tagging as tagging_module
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowGraph
from src.app.shared.context import RequestContext, reset_context, set_context

pytestmark = pytest.mark.asyncio


@dataclass
class _FakeRun:
    org_id: uuid.UUID
    workflow_id: uuid.UUID
    contact_id: uuid.UUID | None = None
    id: uuid.UUID = field(default_factory=uuid.uuid4)


@dataclass
class _FakeStepRun:
    id: uuid.UUID = field(default_factory=uuid.uuid4)


@pytest_asyncio.fixture
async def org_id(test_db):
    org_id = uuid.uuid4()
    await test_db.execute(
        sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, :name, :slug)"),
        {
            "id": str(org_id),
            "name": "Demo",
            "slug": f"demo-{org_id.hex[:6]}",
        },
    )
    await test_db.commit()
    return org_id


@pytest.fixture(autouse=True)
def _reset_registry():
    _clear_registry_for_tests()
    _register_builtins()
    tagging_module.register()
    yield
    _clear_registry_for_tests()
    _register_builtins()
    tagging_module.register()


async def _make_contact(test_db, *, org_id, tags=None):
    contact_id = uuid.uuid4()
    await test_db.execute(
        sql_text(
            "INSERT INTO tbl_contacts (id, org_id, full_name, tags) "
            "VALUES (:id, :org_id, :name, :tags)"
        ),
        {
            "id": str(contact_id),
            "org_id": str(org_id),
            "name": "Asha",
            "tags": tags or [],
        },
    )
    await test_db.commit()
    return contact_id


async def _make_lead(test_db, *, org_id, contact_id, score=10):
    lead = Lead(
        org_id=org_id,
        contact_id=contact_id,
        status=LeadStatus.active,
        pipeline_stage="new",
        source="manual",
        lead_score=score,
    )
    test_db.add(lead)
    await test_db.commit()
    await test_db.refresh(lead)
    return lead


# ---------------------------------------------------------------------------
# add_tag
# ---------------------------------------------------------------------------


async def test_add_tag_happy(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id)
    handler = resolve_action("tagging.add_tag")
    run = _FakeRun(org_id=org_id, workflow_id=uuid.uuid4(), contact_id=contact_id)
    node = {
        "id": "t",
        "type": "tagging.add_tag",
        "config": {"tag": "vip", "target": "contact"},
    }
    token = set_context(RequestContext(org_id=org_id))
    try:
        result = await handler(
            test_db,
            run=run,
            step_run=_FakeStepRun(),
            node=node,
            context={"trigger_payload": {}, "run_state": {}, "contact": None},
        )
    finally:
        reset_context(token)
    assert result.skip_reason is None
    assert result.output["added"] is True
    contact = (await test_db.execute(select(Contact).where(Contact.id == contact_id))).scalar_one()
    assert "vip" in contact.tags


async def test_add_tag_idempotent(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id, tags=["vip"])
    handler = resolve_action("tagging.add_tag")
    run = _FakeRun(org_id=org_id, workflow_id=uuid.uuid4(), contact_id=contact_id)
    node = {"id": "t", "type": "tagging.add_tag", "config": {"tag": "vip"}}
    token = set_context(RequestContext(org_id=org_id))
    try:
        result = await handler(
            test_db,
            run=run,
            step_run=_FakeStepRun(),
            node=node,
            context={"trigger_payload": {}, "run_state": {}, "contact": None},
        )
    finally:
        reset_context(token)
    assert result.skip_reason is None
    assert result.output["added"] is False


# ---------------------------------------------------------------------------
# remove_tag
# ---------------------------------------------------------------------------


async def test_remove_tag_silent_on_missing(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id, tags=["other"])
    handler = resolve_action("tagging.remove_tag")
    run = _FakeRun(org_id=org_id, workflow_id=uuid.uuid4(), contact_id=contact_id)
    node = {"id": "t", "type": "tagging.remove_tag", "config": {"tag": "vip"}}
    token = set_context(RequestContext(org_id=org_id))
    try:
        result = await handler(
            test_db,
            run=run,
            step_run=_FakeStepRun(),
            node=node,
            context={"trigger_payload": {}, "run_state": {}, "contact": None},
        )
    finally:
        reset_context(token)
    assert result.skip_reason is None
    assert result.output["removed"] is False


async def test_remove_tag_present(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id, tags=["vip", "newsletter"])
    handler = resolve_action("tagging.remove_tag")
    run = _FakeRun(org_id=org_id, workflow_id=uuid.uuid4(), contact_id=contact_id)
    node = {"id": "t", "type": "tagging.remove_tag", "config": {"tag": "vip"}}
    token = set_context(RequestContext(org_id=org_id))
    try:
        result = await handler(
            test_db,
            run=run,
            step_run=_FakeStepRun(),
            node=node,
            context={"trigger_payload": {}, "run_state": {}, "contact": None},
        )
    finally:
        reset_context(token)
    assert result.output["removed"] is True
    contact = (await test_db.execute(select(Contact).where(Contact.id == contact_id))).scalar_one()
    assert "vip" not in contact.tags
    assert "newsletter" in contact.tags


# ---------------------------------------------------------------------------
# set_lead_score
# ---------------------------------------------------------------------------


async def test_set_lead_score_set(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id)
    lead = await _make_lead(test_db, org_id=org_id, contact_id=contact_id, score=10)
    handler = resolve_action("tagging.set_lead_score")
    run = _FakeRun(org_id=org_id, workflow_id=uuid.uuid4(), contact_id=contact_id)
    node = {
        "id": "s",
        "type": "tagging.set_lead_score",
        "config": {"operation": "set", "value": 50, "lead_id": str(lead.id)},
    }
    token = set_context(RequestContext(org_id=org_id))
    try:
        result = await handler(
            test_db,
            run=run,
            step_run=_FakeStepRun(),
            node=node,
            context={"trigger_payload": {}, "run_state": {}, "contact": None},
        )
    finally:
        reset_context(token)
    assert result.skip_reason is None
    assert result.output["new_score"] == 50


async def test_set_lead_score_increment(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id)
    lead = await _make_lead(test_db, org_id=org_id, contact_id=contact_id, score=10)
    handler = resolve_action("tagging.set_lead_score")
    run = _FakeRun(org_id=org_id, workflow_id=uuid.uuid4(), contact_id=contact_id)
    node = {
        "id": "s",
        "type": "tagging.set_lead_score",
        "config": {"operation": "increment", "value": 15, "lead_id": str(lead.id)},
    }
    token = set_context(RequestContext(org_id=org_id))
    try:
        result = await handler(
            test_db,
            run=run,
            step_run=_FakeStepRun(),
            node=node,
            context={"trigger_payload": {}, "run_state": {}, "contact": None},
        )
    finally:
        reset_context(token)
    assert result.output["new_score"] == 25
    assert result.output["prior_score"] == 10


async def test_set_lead_score_decrement_clamps_at_zero(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id)
    lead = await _make_lead(test_db, org_id=org_id, contact_id=contact_id, score=5)
    handler = resolve_action("tagging.set_lead_score")
    run = _FakeRun(org_id=org_id, workflow_id=uuid.uuid4(), contact_id=contact_id)
    node = {
        "id": "s",
        "type": "tagging.set_lead_score",
        "config": {"operation": "decrement", "value": 20, "lead_id": str(lead.id)},
    }
    token = set_context(RequestContext(org_id=org_id))
    try:
        result = await handler(
            test_db,
            run=run,
            step_run=_FakeStepRun(),
            node=node,
            context={"trigger_payload": {}, "run_state": {}, "contact": None},
        )
    finally:
        reset_context(token)
    assert result.output["new_score"] == 0


async def test_set_lead_score_crossing_threshold_publishes_event(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id)
    lead = await _make_lead(test_db, org_id=org_id, contact_id=contact_id, score=70)
    handler = resolve_action("tagging.set_lead_score")
    run = _FakeRun(org_id=org_id, workflow_id=uuid.uuid4(), contact_id=contact_id)
    node = {
        "id": "s",
        "type": "tagging.set_lead_score",
        "config": {
            "operation": "increment",
            "value": 10,  # 70 → 80, crosses 75
            "lead_id": str(lead.id),
            "threshold": 75,
        },
    }
    fake_publish = AsyncMock()
    with patch("src.app.core.events.bus.publish", new=fake_publish):
        token = set_context(RequestContext(org_id=org_id))
        try:
            result = await handler(
                test_db,
                run=run,
                step_run=_FakeStepRun(),
                node=node,
                context={"trigger_payload": {}, "run_state": {}, "contact": None},
            )
        finally:
            reset_context(token)
    assert result.output["threshold_crossed"] == "up"
    fake_publish.assert_awaited_once()
    args, kwargs = fake_publish.await_args
    assert args[0] == "lead.score_threshold"


# ---------------------------------------------------------------------------
# add_to_list / remove_from_list — static groups (builder step 10)
# ---------------------------------------------------------------------------


async def _make_group(test_db, *, org_id, dynamic: bool = False) -> uuid.UUID:
    group = ContactGroup(
        org_id=org_id,
        name=f"G-{uuid.uuid4().hex[:6]}",
        is_dynamic=dynamic,
        filter_json={"tags": ["vip"]} if dynamic else None,
    )
    test_db.add(group)
    await test_db.commit()
    return group.id


async def _membership(test_db, *, org_id, contact_id, group_id, step: str):
    token = set_context(RequestContext(org_id=org_id))
    try:
        return await resolve_action(step)(
            test_db,
            run=_FakeRun(org_id=org_id, workflow_id=uuid.uuid4(), contact_id=contact_id),
            step_run=_FakeStepRun(),
            node={"id": "g", "type": step, "config": {"group_id": str(group_id)}},
            context={"trigger_payload": {}, "run_state": {}, "contact": None},
        )
    finally:
        reset_context(token)


async def _is_member(test_db, *, group_id, contact_id) -> bool:
    row = await test_db.execute(
        select(ContactGroupMember.id).where(
            ContactGroupMember.group_id == group_id, ContactGroupMember.contact_id == contact_id
        )
    )
    return row.first() is not None


async def test_add_to_group_then_remove(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id)
    group_id = await _make_group(test_db, org_id=org_id)

    added = await _membership(
        test_db, org_id=org_id, contact_id=contact_id, group_id=group_id, step="tagging.add_to_list"
    )
    again = await _membership(
        test_db, org_id=org_id, contact_id=contact_id, group_id=group_id, step="tagging.add_to_list"
    )
    assert added.skip_reason is None and added.output["added"] is True
    assert again.output["added"] is False, "already a member — no-op"
    assert await _is_member(test_db, group_id=group_id, contact_id=contact_id)

    removed = await _membership(
        test_db,
        org_id=org_id,
        contact_id=contact_id,
        group_id=group_id,
        step="tagging.remove_from_list",
    )
    assert removed.output["removed"] is True
    assert not await _is_member(test_db, group_id=group_id, contact_id=contact_id)


async def test_a_dynamic_group_is_skipped(test_db, org_id):
    contact_id = await _make_contact(test_db, org_id=org_id)
    group_id = await _make_group(test_db, org_id=org_id, dynamic=True)

    result = await _membership(
        test_db, org_id=org_id, contact_id=contact_id, group_id=group_id, step="tagging.add_to_list"
    )

    assert result.skip_reason is not None
    assert not await _is_member(test_db, group_id=group_id, contact_id=contact_id)


async def test_a_group_of_another_org_is_skipped(test_db, org_id):
    other_org = uuid.uuid4()
    await test_db.execute(
        sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, 'Other', :slug)"),
        {"id": str(other_org), "slug": f"other-{other_org.hex[:6]}"},
    )
    await test_db.commit()
    contact_id = await _make_contact(test_db, org_id=org_id)
    foreign_group = await _make_group(test_db, org_id=other_org)

    result = await _membership(
        test_db,
        org_id=org_id,
        contact_id=contact_id,
        group_id=foreign_group,
        step="tagging.add_to_list",
    )

    assert result.skip_reason == "target_not_found"
    assert not await _is_member(test_db, group_id=foreign_group, contact_id=contact_id)


# ---------------------------------------------------------------------------
# Step contracts
# ---------------------------------------------------------------------------


def _one_step(step: str, config: dict) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(id="t1", type="trigger", config={"event_type": "contact.created"}),
            GraphNode(id="s1", type=step, config=config),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="s1")],
    )


def test_tag_and_group_steps_go_live_once_picked():
    validate_graph(_one_step("tagging.add_tag", {"tag": "vip"}), live=True)
    validate_graph(_one_step("tagging.add_to_list", {"group_id": str(uuid.uuid4())}), live=True)

    for step in ("tagging.add_tag", "tagging.add_to_list"):
        validate_graph(_one_step(step, {}))
        with pytest.raises(InvalidGraph):
            validate_graph(_one_step(step, {}), live=True)


@pytest.mark.parametrize(
    ("step", "config"),
    [
        ("tagging.add_tag", {"tag": "x" * 65}),
        ("tagging.add_to_list", {"list_id": str(uuid.uuid4())}),
        ("tagging.add_to_list", {"group_id": "{{lead.group}}"}),
    ],
)
def test_bad_tag_or_group_settings_are_refused(step, config):
    with pytest.raises(InvalidGraph):
        validate_graph(_one_step(step, config))
