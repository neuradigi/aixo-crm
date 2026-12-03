"""lead-tag-nurture Step 5 — the "Lead tagged" trigger.

* Live workflows on ``lead.tagged`` must name a tag.
* A ``lead.tagged`` run is about the lead, so lead stop rules end it.
* ``lead.untagged`` ends a run only when no tag the person kept still
  matches its trigger; adding the tag back starts it again.
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy import text as sql_text

from src.app.core.events.event_catalog import LEAD_CONVERTED, LEAD_TAGGED, LEAD_UNTAGGED
from src.app.core.leads.models import Lead, LeadSource, LeadStatus
from src.app.core.workflows import actions as workflow_actions
from src.app.core.workflows import trigger_handlers
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.models import (
    Workflow,
    WorkflowReEnrollmentRule,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowStatus,
)
from src.app.core.workflows.schemas import WorkflowGraph


def _graph(conditions: dict | None) -> dict:
    config: dict = {"event_type": LEAD_TAGGED}
    if conditions is not None:
        config["conditions"] = conditions
    return {
        "nodes": [
            {"id": "t1", "type": "trigger.lead_tagged", "config": config},
            {"id": "end", "type": "flow.end", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "t1", "target": "end"}],
    }


def _tags(*tags: str) -> dict:
    return {"all": [{"path": "tag", "op": "in", "value": list(tags)}]}


# --- live-tier validation -------------------------------------------------


@pytest.fixture
def builtin_actions():
    """The engine's built-in steps registered, whatever earlier tests left
    in the shared registry; the registry is put back afterwards."""
    saved = dict(workflow_actions._specs)
    workflow_actions._clear_registry_for_tests()
    workflow_actions._register_builtins()
    yield
    workflow_actions._specs.clear()
    workflow_actions._specs.update(saved)


def test_live_lead_tagged_needs_a_tag(builtin_actions):
    with pytest.raises(InvalidGraph, match="needs at least one tag"):
        validate_graph(WorkflowGraph.model_validate(_graph(None)), live=True)
    with pytest.raises(InvalidGraph, match="needs at least one tag"):
        validate_graph(WorkflowGraph.model_validate(_graph(_tags())), live=True)


def test_live_lead_tagged_with_a_tag_is_valid_and_drafts_need_none(builtin_actions):
    validate_graph(WorkflowGraph.model_validate(_graph(_tags("Website"))), live=True)
    validate_graph(WorkflowGraph.model_validate(_graph(_tags())), live=False)


# --- runs: enrol, stop rules, tag removed ---------------------------------


@pytest.fixture(autouse=True)
def _event_sessions_on_test_db(monkeypatch):
    from src.app.shared import db as shared_db
    from tests.conftest import TestSession

    monkeypatch.setattr(shared_db, "async_session", TestSession)


@pytest_asyncio.fixture
async def lead(test_db):
    """An org, a contact and its open lead. Returns (org_id, contact_id, lead_id)."""
    org_id, contact_id = uuid.uuid4(), uuid.uuid4()
    await test_db.execute(
        sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, 'Demo', :slug)"),
        {"id": str(org_id), "slug": f"demo-{org_id.hex[:6]}"},
    )
    await test_db.execute(
        sql_text("INSERT INTO tbl_contacts (id, org_id, full_name) VALUES (:id, :org, 'Ravi')"),
        {"id": str(contact_id), "org": str(org_id)},
    )
    row = Lead(
        org_id=org_id,
        contact_id=contact_id,
        pipeline_stage="new",
        status=LeadStatus.active,
        source=LeadSource.manual,
        custom_data={},
    )
    test_db.add(row)
    await test_db.commit()
    return org_id, contact_id, row.id


async def _workflow(test_db, org_id, conditions: dict, stop_rules: list[str]) -> uuid.UUID:
    wf = Workflow(
        org_id=org_id,
        name=f"WF-{uuid.uuid4().hex[:6]}",
        status=WorkflowStatus.active,
        current_version=1,
        graph=_graph(conditions),
        enabled_event_types=[LEAD_TAGGED],
        re_enrollment_rule=WorkflowReEnrollmentRule.once,
        stop_rules=stop_rules,
    )
    test_db.add(wf)
    await test_db.commit()
    return wf.id


async def _fire(event_type: str, org_id, contact_id, lead_id, **payload) -> None:
    from src.app.core.workflows import engine as workflows_engine

    with patch.object(workflows_engine, "_schedule_process_step"):
        await trigger_handlers._on_event(
            {
                "event_type": event_type,
                "org_id": org_id,
                "event_id": f"{event_type}:{uuid.uuid4().hex}",
                "contact_id": str(contact_id),
                "lead_id": str(lead_id),
                **payload,
            }
        )


async def _runs(test_db, workflow_id: uuid.UUID) -> list[WorkflowRun]:
    test_db.expire_all()  # runs were written by another session
    rows = await test_db.execute(
        select(WorkflowRun)
        .where(WorkflowRun.workflow_id == workflow_id)
        .order_by(WorkflowRun.started_at)
    )
    return list(rows.scalars().all())


def _contact(contact_id, *tags: str) -> dict:
    return {"contact": {"id": str(contact_id), "tags": list(tags)}}


@pytest.mark.asyncio
async def test_matching_tag_starts_a_run_about_the_lead(test_db, lead):
    org_id, contact_id, lead_id = lead
    wf = await _workflow(test_db, org_id, _tags("Website"), [])

    await _fire(LEAD_TAGGED, org_id, contact_id, lead_id, tag="Video")
    assert await _runs(test_db, wf) == []

    await _fire(LEAD_TAGGED, org_id, contact_id, lead_id, tag="Website")
    [run] = await _runs(test_db, wf)
    assert (run.entity_type, run.entity_id) == ("lead", lead_id)


@pytest.mark.asyncio
async def test_tag_matches_regardless_of_case(test_db, lead):
    """Staff typed "website development"; the workflow was set up as
    "Website Development" — it still starts."""
    org_id, contact_id, lead_id = lead
    wf = await _workflow(test_db, org_id, _tags("Website Development"), [])
    await _fire(LEAD_TAGGED, org_id, contact_id, lead_id, tag="website development")
    [run] = await _runs(test_db, wf)
    assert (run.entity_type, run.entity_id) == ("lead", lead_id)


def test_tag_folding_keeps_other_fields_exact():
    conditions = {
        "all": [
            {"path": "tag", "op": "in", "value": ["Website Development"]},
            {"path": "source", "op": "eq", "value": "Meta_Ads"},
        ]
    }
    folded = trigger_handlers._fold_tag_conditions(conditions)
    assert folded["all"][0]["value"] == ["website development"]
    assert folded["all"][1]["value"] == "Meta_Ads"
    payload = trigger_handlers._fold_tag_payload(
        {"tag": "VIP", "lead_tags": ["A"], "contact": {"tags": ["B"]}, "source": "X"}
    )
    assert payload == {"tag": "vip", "lead_tags": ["a"], "contact": {"tags": ["b"]}, "source": "X"}


@pytest.mark.asyncio
async def test_lead_won_stop_rule_ends_a_tagged_run(test_db, lead):
    org_id, contact_id, lead_id = lead
    wf = await _workflow(test_db, org_id, _tags("Website"), ["lead_won", "lead_lost"])
    await _fire(LEAD_TAGGED, org_id, contact_id, lead_id, tag="Website")

    await _fire(LEAD_CONVERTED, org_id, contact_id, lead_id)
    [run] = await _runs(test_db, wf)
    assert run.status == WorkflowRunStatus.completed
    assert run.end_reason == "stop:lead_won"


@pytest.mark.asyncio
async def test_removing_the_only_matching_tag_ends_the_run(test_db, lead):
    org_id, contact_id, lead_id = lead
    wf = await _workflow(test_db, org_id, _tags("Website"), [])
    await _fire(LEAD_TAGGED, org_id, contact_id, lead_id, tag="Website")

    await _fire(LEAD_UNTAGGED, org_id, contact_id, lead_id, tag="Website", **_contact(contact_id))
    [run] = await _runs(test_db, wf)
    assert run.status == WorkflowRunStatus.canceled
    assert run.end_reason == "tag_removed"


@pytest.mark.asyncio
async def test_removing_one_of_two_matching_tags_keeps_the_run(test_db, lead):
    org_id, contact_id, lead_id = lead
    wf = await _workflow(test_db, org_id, _tags("Website", "App"), [])
    await _fire(LEAD_TAGGED, org_id, contact_id, lead_id, tag="Website")

    await _fire(
        LEAD_UNTAGGED, org_id, contact_id, lead_id, tag="Website", **_contact(contact_id, "App")
    )
    [run] = await _runs(test_db, wf)
    assert run.status == WorkflowRunStatus.pending


@pytest.mark.asyncio
async def test_adding_the_tag_back_starts_the_nurture_again(test_db, lead):
    org_id, contact_id, lead_id = lead
    wf = await _workflow(test_db, org_id, _tags("Website"), [])
    await _fire(LEAD_TAGGED, org_id, contact_id, lead_id, tag="Website")
    await _fire(LEAD_UNTAGGED, org_id, contact_id, lead_id, tag="Website", **_contact(contact_id))

    await _fire(LEAD_TAGGED, org_id, contact_id, lead_id, tag="Website")
    first, second = await _runs(test_db, wf)
    assert first.end_reason == "tag_removed"
    assert second.status == WorkflowRunStatus.pending
