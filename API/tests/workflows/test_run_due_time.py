"""workflow-sequences Steps 1-2 — waiting runs survive; one worker per
step; the sweep is fair; runs can't live forever.

Every ``pending`` run carries ``next_step_at``; a step runs only after a
compare-and-set claim; runs parked on a wait-for-event are woken only by
``resume_run``; the reaper looks only at runs stuck in ``running``. The
sweep takes at most a share per org and skips runs already queued.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy import text as sql_text
from sqlalchemy.exc import IntegrityError

from src.app.core.workflows import data_access as workflows_da
from src.app.core.workflows import engine as workflows_engine
from src.app.core.workflows.actions import _clear_registry_for_tests, _register_builtins
from src.app.core.workflows.actions import flow_control as _flow_control
from src.app.core.workflows.models import (
    Workflow,
    WorkflowEventWait,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStatus,
    WorkflowStepRun,
    WorkflowStepRunStatus,
)

pytestmark = pytest.mark.asyncio


async def _new_org(test_db) -> uuid.UUID:
    org_id = uuid.uuid4()
    await test_db.execute(
        sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, :name, :slug)"),
        {"id": str(org_id), "name": "Demo", "slug": f"demo-{org_id.hex[:6]}"},
    )
    await test_db.commit()
    return org_id


@pytest_asyncio.fixture
async def org_id(test_db):
    return await _new_org(test_db)


@pytest.fixture(autouse=True)
def _registry():
    _clear_registry_for_tests()
    _register_builtins()
    _flow_control.register()
    yield
    _clear_registry_for_tests()
    _register_builtins()


@pytest.fixture
def engine_sessions(test_db, monkeypatch):
    """Point the engine's own session factory at the test database."""
    import src.app.shared.db as shared_db
    from tests.conftest import TestSession

    monkeypatch.setattr(shared_db, "async_session", TestSession)
    return TestSession


async def _workflow(test_db, *, org_id, nodes, edges) -> Workflow:
    wf = Workflow(
        org_id=org_id,
        name=f"WF-{uuid.uuid4().hex[:6]}",
        status=WorkflowStatus.active,
        current_version=1,
        graph={"nodes": nodes, "edges": edges},
        enabled_event_types=["lead.created"],
    )
    test_db.add(wf)
    await test_db.commit()
    await test_db.refresh(wf)
    return wf


async def _run(
    test_db,
    *,
    org_id,
    workflow_id,
    node_id: str,
    status: WorkflowRunStatus = WorkflowRunStatus.pending,
    next_step_at: datetime | None = None,
    claimed_at: datetime | None = None,
    started_at: datetime | None = None,
    dispatched_at: datetime | None = None,
) -> WorkflowRun:
    now = datetime.now(UTC)
    run = WorkflowRun(
        org_id=org_id,
        workflow_id=workflow_id,
        version=1,
        status=status,
        current_node_id=node_id,
        next_step_at=next_step_at if next_step_at is not None else now,
        claimed_at=claimed_at,
        dispatched_at=dispatched_at,
        started_at=started_at or now,
        state={},
    )
    test_db.add(run)
    await test_db.commit()
    await test_db.refresh(run)
    return run


async def _fresh(engine_sessions, run_id) -> WorkflowRun:
    async with engine_sessions() as s:
        return (await s.execute(select(WorkflowRun).where(WorkflowRun.id == run_id))).scalar_one()


_WAIT_GRAPH = {
    "nodes": [
        {"id": "t1", "type": "trigger.lead_created", "config": {}},
        {"id": "w1", "type": "flow_control.wait", "config": {"delay_seconds": 3 * 86400}},
        {"id": "end", "type": "flow.end", "config": {}},
    ],
    "edges": [
        {"id": "e1", "source": "t1", "target": "w1"},
        {"id": "e2", "source": "w1", "target": "end"},
    ],
}


async def test_start_run_sets_due_time(test_db, org_id):
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    with patch.object(workflows_engine, "_schedule_process_step"):
        run = await workflows_engine.start_run(
            test_db, workflow=wf, contact_id=None, trigger_event_id="ev-1"
        )
    assert run.status == WorkflowRunStatus.pending
    assert run.next_step_at is not None
    assert run.next_step_at <= datetime.now(UTC)


async def test_run_parked_three_days_is_not_reaped_and_resumes_when_due(
    test_db, org_id, engine_sessions
):
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    now = datetime.now(UTC)
    run = await _run(
        test_db,
        org_id=org_id,
        workflow_id=wf.id,
        node_id="w1",
        next_step_at=now + timedelta(minutes=5),
        started_at=now - timedelta(days=3),
    )

    stats = await workflows_engine.reap_interrupted_runs(now=now)
    assert stats == {"rerun": 0, "moved_on": 0, "errored": 0}
    assert (await _fresh(engine_sessions, run.id)).status == WorkflowRunStatus.pending

    async with engine_sessions() as s:
        assert run.id not in {r.id for r in await workflows_da.list_runs_due_for_resume(s, now=now)}
        later = now + timedelta(minutes=6)
        assert run.id in {r.id for r in await workflows_da.list_runs_due_for_resume(s, now=later)}

    await test_db.execute(
        sql_text("UPDATE tbl_workflow_runs SET next_step_at = :t WHERE id = :id"),
        {"t": now - timedelta(seconds=1), "id": str(run.id)},
    )
    await test_db.commit()
    with patch.object(workflows_engine, "_schedule_process_step"):
        await workflows_engine.process_step(run.id)  # wait done -> hop to end
        await workflows_engine.process_step(run.id)  # end
    assert (await _fresh(engine_sessions, run.id)).status == WorkflowRunStatus.completed


async def test_claim_twice_executes_once(test_db, org_id, engine_sessions):
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    run = await _run(test_db, org_id=org_id, workflow_id=wf.id, node_id="end")
    now = datetime.now(UTC)

    async with engine_sessions() as s1:
        first = await workflows_da.claim_due_run(s1, run_id=run.id, now=now)
        await s1.commit()
    async with engine_sessions() as s2:
        second = await workflows_da.claim_due_run(s2, run_id=run.id, now=now)
        await s2.commit()

    assert first is not None and first.status == WorkflowRunStatus.running
    assert first.claimed_at is not None
    assert second is None


async def test_claim_before_due_does_nothing(test_db, org_id, engine_sessions):
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    now = datetime.now(UTC)
    run = await _run(
        test_db,
        org_id=org_id,
        workflow_id=wf.id,
        node_id="w1",
        next_step_at=now + timedelta(hours=1),
    )

    with patch.object(workflows_engine, "_schedule_process_step"):
        result = await workflows_engine.process_step(run.id)

    assert result == {"status": "not_claimable"}
    fresh = await _fresh(engine_sessions, run.id)
    assert fresh.status == WorkflowRunStatus.pending
    assert fresh.current_node_id == "w1"


async def test_event_wait_run_is_only_woken_by_resume_run_once(test_db, org_id, engine_sessions):
    wf = await _workflow(
        test_db,
        org_id=org_id,
        nodes=[
            {"id": "t1", "type": "trigger.lead_created", "config": {}},
            {
                "id": "wfe",
                "type": "flow_control.wait_for_event",
                "config": {"event_type": "email.replied", "max_wait_seconds": 3600},
            },
            {"id": "end", "type": "flow.end", "config": {}},
        ],
        edges=[
            {"id": "e1", "source": "t1", "target": "wfe"},
            {"id": "e2", "source": "wfe", "target": "end", "label": "event_received"},
            {"id": "e3", "source": "wfe", "target": "end", "label": "timeout"},
        ],
    )
    now = datetime.now(UTC)
    run = await _run(
        test_db,
        org_id=org_id,
        workflow_id=wf.id,
        node_id="wfe",
        next_step_at=now - timedelta(minutes=1),
    )
    wait = WorkflowEventWait(
        org_id=org_id,
        run_id=run.id,
        node_id="wfe",
        event_type="email.replied",
        expires_at=now - timedelta(minutes=1),
    )
    test_db.add(wait)
    await test_db.commit()
    await test_db.refresh(wait)

    async with engine_sessions() as s:
        assert run.id not in {r.id for r in await workflows_da.list_runs_due_for_resume(s, now=now)}
        assert await workflows_da.claim_due_run(s, run_id=run.id, now=now) is None
        await s.rollback()

    with patch.object(workflows_engine, "_schedule_process_step"):
        first = await workflows_engine.resume_run(
            run.id, output_edge_label="timeout", wait_id=wait.id, node_id="wfe"
        )
        second = await workflows_engine.resume_run(
            run.id, output_edge_label="event_received", wait_id=wait.id, node_id="wfe"
        )

    assert first["status"] == WorkflowRunStatus.pending.value
    assert second == {"status": "not_claimable"}
    fresh = await _fresh(engine_sessions, run.id)
    assert fresh.current_node_id == "end"
    async with engine_sessions() as s:
        left = await s.execute(select(WorkflowEventWait).where(WorkflowEventWait.id == wait.id))
        assert left.scalar_one_or_none() is None


async def _stuck_run(test_db, *, org_id, workflow_id, node_id: str, minutes: int) -> WorkflowRun:
    claimed = datetime.now(UTC) - timedelta(minutes=minutes)
    run = await _run(
        test_db,
        org_id=org_id,
        workflow_id=workflow_id,
        node_id=node_id,
        status=WorkflowRunStatus.running,
        claimed_at=claimed,
        started_at=claimed,
    )
    test_db.add(
        WorkflowStepRun(
            org_id=org_id,
            run_id=run.id,
            node_id=node_id,
            step_index=0,
            status=WorkflowStepRunStatus.running,
            payload={},
        )
    )
    await test_db.commit()
    return run


async def _step_rows(engine_sessions, run_id) -> list[WorkflowStepRun]:
    async with engine_sessions() as s:
        rows = await s.execute(select(WorkflowStepRun).where(WorkflowStepRun.run_id == run_id))
        return list(rows.scalars().all())


async def test_interrupted_send_is_not_repeated_and_run_moves_on(test_db, org_id, engine_sessions):
    wf = await _workflow(
        test_db,
        org_id=org_id,
        nodes=[
            {"id": "t1", "type": "trigger.lead_created", "config": {}},
            {"id": "s1", "type": "send.email", "config": {}},
            {"id": "end", "type": "flow.end", "config": {}},
        ],
        edges=[
            {"id": "e1", "source": "t1", "target": "s1"},
            {"id": "e2", "source": "s1", "target": "end"},
        ],
    )
    run = await _stuck_run(test_db, org_id=org_id, workflow_id=wf.id, node_id="s1", minutes=20)

    with patch.object(workflows_engine, "_schedule_process_step") as sched:
        stats = await workflows_engine.reap_interrupted_runs()

    assert stats["moved_on"] == 1
    fresh = await _fresh(engine_sessions, run.id)
    assert fresh.status == WorkflowRunStatus.pending
    assert fresh.current_node_id == "end"
    sched.assert_called_once_with(run.id)
    [step] = await _step_rows(engine_sessions, run.id)
    assert step.status == WorkflowStepRunStatus.errored
    assert step.error == "interrupted"


async def test_interrupted_branch_is_rerun(test_db, org_id, engine_sessions):
    wf = await _workflow(
        test_db,
        org_id=org_id,
        nodes=[
            {"id": "t1", "type": "trigger.lead_created", "config": {}},
            {"id": "b1", "type": "branch.if", "config": {"branches": []}},
            {"id": "end", "type": "flow.end", "config": {}},
        ],
        edges=[
            {"id": "e1", "source": "t1", "target": "b1"},
            {"id": "e2", "source": "b1", "target": "end", "label": "else"},
        ],
    )
    run = await _stuck_run(test_db, org_id=org_id, workflow_id=wf.id, node_id="b1", minutes=20)

    with patch.object(workflows_engine, "_schedule_process_step"):
        stats = await workflows_engine.reap_interrupted_runs()

    assert stats["rerun"] == 1
    fresh = await _fresh(engine_sessions, run.id)
    assert fresh.status == WorkflowRunStatus.pending
    assert fresh.current_node_id == "b1"
    assert fresh.next_step_at is not None


async def test_recently_claimed_run_is_left_alone(test_db, org_id, engine_sessions):
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    run = await _stuck_run(test_db, org_id=org_id, workflow_id=wf.id, node_id="end", minutes=5)

    stats = await workflows_engine.reap_interrupted_runs()

    assert stats == {"rerun": 0, "moved_on": 0, "errored": 0}
    assert (await _fresh(engine_sessions, run.id)).status == WorkflowRunStatus.running


async def test_pending_run_without_due_time_is_rejected(test_db, org_id):
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    test_db.add(
        WorkflowRun(
            org_id=org_id,
            workflow_id=wf.id,
            version=1,
            status=WorkflowRunStatus.pending,
            current_node_id="t1",
            state={},
        )
    )
    with pytest.raises(IntegrityError):
        await test_db.commit()
    await test_db.rollback()


# ---------------------------------------------------------------------------
# Step 2 — fair sweep, dispatch lease, run limits
# ---------------------------------------------------------------------------


async def test_sweep_gives_each_org_its_share(test_db, org_id, engine_sessions):
    other_org = await _new_org(test_db)
    wf_a = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    wf_b = await _workflow(test_db, org_id=other_org, **_WAIT_GRAPH)
    now = datetime.now(UTC)
    test_db.add_all(
        [
            WorkflowRun(
                org_id=org_id,
                workflow_id=wf_a.id,
                version=1,
                status=WorkflowRunStatus.pending,
                current_node_id="w1",
                next_step_at=now - timedelta(hours=1, seconds=i),
                state={},
            )
            for i in range(30)
        ]
    )
    await test_db.commit()
    b_run = await _run(
        test_db,
        org_id=other_org,
        workflow_id=wf_b.id,
        node_id="w1",
        next_step_at=now - timedelta(minutes=1),
    )

    async with engine_sessions() as s:
        rows = await workflows_da.list_runs_due_for_resume(s, now=now, per_org=25, limit=500)

    assert Counter(r.org_id for r in rows)[org_id] == 25
    assert b_run.id in {r.id for r in rows}


async def test_dispatch_lease_and_sweep_marks_what_it_queues(test_db, org_id, engine_sessions):
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    now = datetime.now(UTC)
    due = now - timedelta(minutes=10)
    queued = await _run(
        test_db,
        org_id=org_id,
        workflow_id=wf.id,
        node_id="w1",
        next_step_at=due,
        dispatched_at=now - timedelta(minutes=1),
    )
    lost = await _run(
        test_db,
        org_id=org_id,
        workflow_id=wf.id,
        node_id="w1",
        next_step_at=due,
        dispatched_at=now - timedelta(minutes=6),
    )
    never = await _run(test_db, org_id=org_id, workflow_id=wf.id, node_id="w1", next_step_at=due)

    async with engine_sessions() as s:
        listed = await workflows_da.list_runs_due_for_resume(
            s, now=now, lease_before=now - workflows_engine.DISPATCH_LEASE
        )
    ids = {r.id for r in listed}
    assert queued.id not in ids
    assert lost.id in ids and never.id in ids

    with patch.object(workflows_engine, "_schedule_process_step") as sched:
        first = await workflows_engine.resume_after_wait(now=now)
        second = await workflows_engine.resume_after_wait(now=now)

    assert first["dispatched"] == 2
    assert second["dispatched"] == 0
    assert {c.args[0] for c in sched.call_args_list} == {lost.id, never.id}


async def test_parking_on_a_wait_clears_the_dispatch_lease(test_db, org_id, engine_sessions):
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    now = datetime.now(UTC)
    run = await _run(test_db, org_id=org_id, workflow_id=wf.id, node_id="t1", dispatched_at=now)

    with patch.object(workflows_engine, "_schedule_process_step"):
        await workflows_engine.process_step(run.id)

    fresh = await _fresh(engine_sessions, run.id)
    assert fresh.current_node_id == "w1"
    assert fresh.status == WorkflowRunStatus.pending
    assert fresh.dispatched_at is None
    assert fresh.next_step_at > now + timedelta(days=2)


async def test_run_at_the_step_limit_is_stopped(test_db, org_id, engine_sessions, monkeypatch):
    monkeypatch.setattr(workflows_engine, "MAX_STEPS_PER_RUN", 2)
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    run = await _run(test_db, org_id=org_id, workflow_id=wf.id, node_id="end")
    test_db.add_all(
        [
            WorkflowStepRun(
                org_id=org_id,
                run_id=run.id,
                node_id="t1",
                step_index=i,
                status=WorkflowStepRunStatus.completed,
                payload={},
            )
            for i in range(2)
        ]
    )
    await test_db.commit()

    with patch.object(workflows_engine, "_schedule_process_step"):
        result = await workflows_engine.process_step(run.id)

    assert result["reason"] == "run_limit"
    fresh = await _fresh(engine_sessions, run.id)
    assert fresh.status == WorkflowRunStatus.errored
    assert fresh.error.startswith("Stopped: the run took more than")
    assert len(await _step_rows(engine_sessions, run.id)) == 2


async def test_run_past_its_lifetime_is_stopped(test_db, org_id, engine_sessions):
    wf = await _workflow(test_db, org_id=org_id, **_WAIT_GRAPH)
    run = await _run(
        test_db,
        org_id=org_id,
        workflow_id=wf.id,
        node_id="end",
        started_at=datetime.now(UTC) - timedelta(days=401),
    )

    with patch.object(workflows_engine, "_schedule_process_step"):
        await workflows_engine.process_step(run.id)

    fresh = await _fresh(engine_sessions, run.id)
    assert fresh.status == WorkflowRunStatus.errored
    assert "lifetime limit" in fresh.error
    assert await _step_rows(engine_sessions, run.id) == []


# ---------------------------------------------------------------------------
# Step 5 — a "days later, at a time" Wait parks in the org's timezone
# ---------------------------------------------------------------------------


async def test_days_at_time_wait_parks_in_each_orgs_timezone(test_db, org_id, engine_sessions):
    other_org = await _new_org(test_db)
    await test_db.execute(
        sql_text("UPDATE tbl_organizations SET timezone = :tz WHERE id = :id"),
        {"tz": "Asia/Kolkata", "id": str(org_id)},
    )
    await test_db.execute(
        sql_text("UPDATE tbl_organizations SET timezone = :tz WHERE id = :id"),
        {"tz": "America/New_York", "id": str(other_org)},
    )
    await test_db.commit()
    graph = {
        "nodes": [
            {"id": "t1", "type": "trigger.lead_created", "config": {}},
            {
                "id": "w1",
                "type": "flow_control.wait",
                "config": {"mode": "days_at_time", "days": 1, "at_time": "10:00"},
            },
            {"id": "end", "type": "flow.end", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "t1", "target": "w1"},
            {"id": "e2", "source": "w1", "target": "end"},
        ],
    }
    parked = {}
    for org in (org_id, other_org):
        wf = await _workflow(test_db, org_id=org, **graph)
        run = await _run(test_db, org_id=org, workflow_id=wf.id, node_id="t1")
        with patch.object(workflows_engine, "_schedule_process_step"):
            await workflows_engine.process_step(run.id)
        parked[org] = await _fresh(engine_sessions, run.id)

    from zoneinfo import ZoneInfo

    for org, tz in ((org_id, "Asia/Kolkata"), (other_org, "America/New_York")):
        fresh = parked[org]
        assert fresh.current_node_id == "w1"
        local = fresh.next_step_at.astimezone(ZoneInfo(tz))
        assert local.hour == 10 and local.minute < 15
