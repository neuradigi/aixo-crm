"""The server owns workflow-level fields (`tasks/workflow-builder-contract`
steps 6b / 6c, D10 / D11): the goal is derived from the graph's one Goal step
on every save — clients can't send it, or the status — and the re-enrolment
rule lives on the workflow row only, never in the trigger step."""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import text as sql_text

from src.app.core.workflows import seeds, templates_gallery
from src.app.core.workflows import service as workflows_service
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.schemas import WorkflowCreate, WorkflowGraph, WorkflowUpdate
from src.app.shared.context import RequestContext, reset_context, set_context
from tests.workflows.test_version_history import _make_workflow, _trigger_send_goal_graph

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def org_id(test_db):
    org_id = uuid.uuid4()
    await test_db.execute(
        sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, 'Org', :slug)"),
        {"id": str(org_id), "slug": f"org-{org_id.hex[:8]}"},
    )
    await test_db.commit()
    token = set_context(RequestContext(org_id=org_id))
    yield org_id
    reset_context(token)


def _without_goal() -> WorkflowGraph:
    graph = _trigger_send_goal_graph()
    graph["nodes"] = [n for n in graph["nodes"] if n["type"] != "flow_control.goal"]
    graph["edges"] = [e for e in graph["edges"] if e["target"] != "g1"]
    return WorkflowGraph.model_validate(graph)


def _is_trigger(node: dict) -> bool:
    return node["type"] == "trigger" or node["type"].startswith("trigger.")


# --- goal -------------------------------------------------------------------------


def test_saves_cannot_send_the_goal_or_the_status():
    with pytest.raises(ValidationError):
        WorkflowUpdate(goal_node_id="g1", expected_version=1)
    with pytest.raises(ValidationError):
        WorkflowUpdate(status="active", expected_version=1)
    with pytest.raises(ValidationError):
        WorkflowCreate(name="New", goal_node_id="g1")


async def test_create_takes_the_goal_from_the_graph(test_db, org_id):
    workflow = await _make_workflow(test_db, org_id=org_id)

    assert workflow.goal_node_id == "g1"


async def test_saving_a_graph_without_a_goal_clears_it(test_db, org_id):
    workflow = await _make_workflow(test_db, org_id=org_id)

    updated = await workflows_service.update_workflow(
        test_db,
        org_id=org_id,
        user_id=None,
        workflow_id=workflow.id,
        payload=WorkflowUpdate(graph=_without_goal(), expected_version=1),
    )

    assert updated.goal_node_id is None


async def test_rollback_takes_the_goal_from_the_restored_graph(test_db, org_id):
    workflow = await _make_workflow(test_db, org_id=org_id)
    workflow_id = workflow.id
    await workflows_service.update_workflow(
        test_db,
        org_id=org_id,
        user_id=None,
        workflow_id=workflow_id,
        payload=WorkflowUpdate(graph=_without_goal(), expected_version=1),
    )

    rolled = await workflows_service.rollback_workflow(
        test_db,
        org_id=org_id,
        user_id=None,
        workflow_id=workflow_id,
        target_version=1,
        expected_version=2,
    )

    assert rolled.goal_node_id == "g1"


async def test_two_goal_steps_cannot_be_saved(test_db, org_id):
    graph = _trigger_send_goal_graph()
    graph["nodes"].append({"id": "g2", "type": "flow_control.goal", "config": {}})
    graph["edges"].append({"id": "e3", "source": "t1", "target": "g2", "label": None})

    with pytest.raises(InvalidGraph, match="only one Goal step"):
        await workflows_service.create_workflow(
            test_db,
            org_id=org_id,
            user_id=None,
            payload=WorkflowCreate(name="Two goals", graph=WorkflowGraph.model_validate(graph)),
        )


# --- re-enrolment rule ------------------------------------------------------------------


def test_built_in_triggers_leave_the_re_enrol_rule_to_the_workflow():
    graphs = [entry.graph_preview for entry in templates_gallery.CATALOG] + [
        seeds._build_preset_graph(spec, template_id=str(uuid.uuid4()))
        for spec in seeds._PRESET_SPECS
    ]

    for graph in graphs:
        trigger = next(node for node in graph["nodes"] if _is_trigger(node))
        assert "re_enrollment_rule" not in trigger["config"]
