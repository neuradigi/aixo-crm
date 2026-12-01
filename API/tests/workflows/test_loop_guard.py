"""Loops can't run away (`tasks/workflow-builder-contract` step 5, D6): a run
started from inside another run's step is one hop deeper and past the limit is
recorded as stopped; "Enroll in workflow" links that close a circle among
active workflows can't go live; a step can't enroll a contact into its own
workflow."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import text as sql_text

from src.app.core.workflows import engine
from src.app.core.workflows import service as workflows_service
from src.app.core.workflows.actions import lifecycle, register_action, unregister_action
from src.app.core.workflows.engine import MAX_CHAIN_DEPTH, ActionResult
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.models import (
    Workflow,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStatus,
)
from src.app.shared.context import RequestContext, reset_context, set_context

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def org_id(test_db):
    org_id = uuid.uuid4()
    await test_db.execute(
        sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, 'Org', :slug)"),
        {"id": str(org_id), "slug": f"org-{org_id.hex[:8]}"},
    )
    await test_db.commit()
    return org_id


@pytest.fixture(autouse=True)
def _scheduled(monkeypatch):
    """Runs the engine would hand to Celery."""
    scheduled: list[uuid.UUID] = []
    monkeypatch.setattr(engine, "_schedule_process_step", scheduled.append)
    lifecycle.register()
    return scheduled


def _graph(*, enroll_into: uuid.UUID | None = None, step_type: str | None = None) -> dict:
    nodes = [{"id": "t1", "type": "trigger", "config": {"event_type": "lead.created"}}]
    edges = []
    if enroll_into is not None or step_type is not None:
        config = {"workflow_id": str(enroll_into)} if enroll_into is not None else {}
        nodes.append(
            {"id": "n1", "type": step_type or "lifecycle.enroll_in_workflow", "config": config}
        )
        edges.append({"id": "e1", "source": "t1", "target": "n1", "label": None})
    return {"nodes": nodes, "edges": edges}


async def _workflow(
    test_db, *, org_id, name: str, status=WorkflowStatus.draft, graph: dict | None = None
) -> Workflow:
    workflow = Workflow(
        org_id=org_id,
        name=name,
        status=status,
        current_version=1,
        graph=graph or _graph(),
        enabled_event_types=["lead.created"],
    )
    test_db.add(workflow)
    await test_db.commit()
    await test_db.refresh(workflow)
    return workflow


async def _activate(test_db, *, org_id, workflow_id) -> Workflow:
    token = set_context(RequestContext(org_id=org_id))
    try:
        return await workflows_service.change_status(
            test_db, org_id=org_id, user_id=None, workflow_id=workflow_id, new_status="active"
        )
    finally:
        reset_context(token)


# --- chain depth -----------------------------------------------------------------------


async def _start(test_db, workflow: Workflow, *, parent_depth: int | None) -> WorkflowRun:
    token = engine._running_chain_depth.set(parent_depth)
    try:
        return await engine.start_run(
            test_db, workflow=workflow, contact_id=None, trigger_event_id=None
        )
    finally:
        engine._running_chain_depth.reset(token)


async def test_runs_started_outside_a_step_start_at_zero(test_db, org_id, _scheduled):
    workflow = await _workflow(test_db, org_id=org_id, name="W", status=WorkflowStatus.active)

    run = await _start(test_db, workflow, parent_depth=None)

    assert run.chain_depth == 0
    assert _scheduled == [run.id]


async def test_a_run_started_inside_a_step_is_one_hop_deeper(test_db, org_id, _scheduled):
    workflow = await _workflow(test_db, org_id=org_id, name="W", status=WorkflowStatus.active)

    run = await _start(test_db, workflow, parent_depth=MAX_CHAIN_DEPTH - 1)

    assert run.chain_depth == MAX_CHAIN_DEPTH
    assert run.status == WorkflowRunStatus.pending
    assert _scheduled == [run.id]


async def test_a_run_past_the_limit_is_recorded_as_stopped(test_db, org_id, _scheduled):
    workflow = await _workflow(test_db, org_id=org_id, name="W", status=WorkflowStatus.active)

    run = await _start(test_db, workflow, parent_depth=MAX_CHAIN_DEPTH)

    assert run.chain_depth == MAX_CHAIN_DEPTH + 1
    assert run.status == WorkflowRunStatus.canceled
    assert "loop guard" in run.error
    assert run.completed_at is not None
    assert _scheduled == [], "a stopped run is never scheduled"


async def test_a_step_runs_with_its_runs_depth(test_db, org_id):
    seen: list[int | None] = []

    async def _probe(session, *, run, step_run, node, context):
        seen.append(engine._running_chain_depth.get())
        return ActionResult()

    register_action("test.probe", lambda: _probe)
    try:
        workflow = await _workflow(
            test_db,
            org_id=org_id,
            name="W",
            status=WorkflowStatus.active,
            graph=_graph(step_type="test.probe"),
        )
        run = WorkflowRun(
            org_id=org_id,
            workflow_id=workflow.id,
            version=1,
            contact_id=None,
            trigger_payload={},
            status=WorkflowRunStatus.running,
            current_node_id="n1",
            state={},
            chain_depth=3,
        )
        test_db.add(run)
        await test_db.commit()
        await test_db.refresh(run)

        token = set_context(RequestContext(org_id=org_id))
        try:
            await engine._execute_current_node(test_db, run)
        finally:
            reset_context(token)
    finally:
        unregister_action("test.probe")

    assert seen == [3]
    assert engine._running_chain_depth.get() is None


# --- enrolment loops -------------------------------------------------------------------


async def test_activating_the_workflow_that_closes_a_loop_is_refused(test_db, org_id):
    nurture = await _workflow(test_db, org_id=org_id, name="Nurture")
    welcome = await _workflow(
        test_db, org_id=org_id, name="Welcome", graph=_graph(enroll_into=nurture.id)
    )
    nurture.graph = _graph(enroll_into=welcome.id)
    nurture.status = WorkflowStatus.active
    await test_db.commit()

    with pytest.raises(InvalidGraph) as exc:
        await _activate(test_db, org_id=org_id, workflow_id=welcome.id)
    assert exc.value.reason == (
        "Turning this on would make workflows enroll each other in a loop: "
        "this workflow -> 'Nurture' -> this workflow"
    )


async def test_a_workflow_enrolling_into_itself_cant_go_live(test_db, org_id):
    workflow = await _workflow(test_db, org_id=org_id, name="Self")
    workflow.graph = _graph(enroll_into=workflow.id)
    await test_db.commit()

    with pytest.raises(InvalidGraph) as exc:
        await _activate(test_db, org_id=org_id, workflow_id=workflow.id)
    assert "enrolls contacts into itself" in exc.value.reason


async def test_a_chain_without_a_loop_can_go_live(test_db, org_id):
    nurture = await _workflow(test_db, org_id=org_id, name="Nurture", status=WorkflowStatus.active)
    welcome = await _workflow(
        test_db, org_id=org_id, name="Welcome", graph=_graph(enroll_into=nurture.id)
    )

    activated = await _activate(test_db, org_id=org_id, workflow_id=welcome.id)

    assert activated.status == WorkflowStatus.active


async def test_enrolling_into_its_own_workflow_is_skipped_at_run_time():
    workflow_id = uuid.uuid4()
    run = SimpleNamespace(org_id=uuid.uuid4(), workflow_id=workflow_id, contact_id=uuid.uuid4())

    result = await lifecycle._enroll_in_workflow(
        None,
        run=run,
        step_run=None,
        node={"config": {"workflow_id": str(workflow_id)}},
        context={},
    )

    assert result.skip_reason == "validation_failed"
    assert result.output["reason"] == "self_enroll"
