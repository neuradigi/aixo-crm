"""If/else on the shared condition builder (`tasks/workflow-builder-contract`
step 7b, D9): the engine's `branches` + `else` shape is the step's contract,
conditions use the trigger's field paths, and they're checked against the run's
current lead / contact rather than the enrolment snapshot."""

from __future__ import annotations

import pathlib
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.app.core.leads.models import LeadSource, LeadStatus
from src.app.core.workflows.actions import flow_control
from src.app.core.workflows.engine import _build_handler_context
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowGraph


@pytest.fixture(autouse=True)
def _flow_steps_registered():
    flow_control.register()


def _if_else(config: dict) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(id="t1", type="trigger", config={"event_type": "lead.created"}),
            GraphNode(id="if1", type="branch.if", config=config),
            GraphNode(id="yes1", type="flow.end", config={}),
            GraphNode(id="else1", type="flow.end", config={}),
        ],
        edges=[
            GraphEdge(id="e1", source="t1", target="if1"),
            GraphEdge(id="e2", source="if1", target="yes1", label="yes"),
            GraphEdge(id="e3", source="if1", target="else1", label="else"),
        ],
    )


_WON = {"all": [{"path": "lead.status", "op": "eq", "value": "won"}]}


# --- the step's contract ----------------------------------------------------------


def test_what_the_editor_saves_goes_live():
    validate_graph(_if_else({"branches": [{"label": "yes", "conditions": _WON}]}), live=True)


def test_a_draft_may_wait_for_its_condition_but_live_may_not():
    half_built = _if_else({"branches": [{"label": "yes"}]})
    validate_graph(half_built)

    with pytest.raises(InvalidGraph, match="conditions"):
        validate_graph(half_built, live=True)


def test_the_old_canvas_shape_is_refused():
    # Its `yes` exit belongs to no arm, and `conditions` isn't a setting.
    with pytest.raises(InvalidGraph):
        validate_graph(_if_else({"conditions": {"kind": "and", "children": []}}))


# --- what the conditions read ------------------------------------------------------


async def _branch(conditions: dict, context: dict) -> str:
    node = {"config": {"branches": [{"label": "yes", "conditions": conditions}]}}
    result = await flow_control._branch_handler(
        None, run=None, step_run=None, node=node, context=context
    )
    return result.next_edge_label


async def test_trigger_field_paths_work_and_the_current_lead_wins():
    payload = {"source": "widget", "lead": {"status": "new", "budget": 100.0}}
    context = {
        "trigger_payload": payload,
        "run_state": {},
        "contact": {"email": "now@example.com"},
        "lead": {**payload["lead"], "status": "won"},
    }

    assert (
        await _branch({"all": [{"path": "source", "op": "eq", "value": "widget"}]}, context)
        == "yes"
    )
    assert await _branch(_WON, context) == "yes"
    assert (
        await _branch({"all": [{"path": "lead.budget", "op": "gt", "value": 50}]}, context) == "yes"
    )
    assert (
        await _branch(
            {"all": [{"path": "contact.email", "op": "eq", "value": "now@example.com"}]},
            context,
        )
        == "yes"
    )
    assert (
        await _branch({"all": [{"path": "source", "op": "eq", "value": "manual"}]}, context)
        == "else"
    )


async def test_the_run_context_carries_the_leads_current_values():
    run = SimpleNamespace(
        contact_id=None,
        trigger_payload={"lead": {"status": "new", "source": "manual"}},
        state={},
        entity_type="lead",
    )
    lead = SimpleNamespace(
        id=uuid.uuid4(),
        status=LeadStatus.won,
        pipeline_stage="won",
        assigned_to_id=None,
        source=list(LeadSource)[0],
        lead_score=42,
        budget=Decimal("1500.50"),
        custom_data={"tier": "gold"},
    )

    context = await _build_handler_context(None, run, record=lead)

    assert context["lead"]["status"] == LeadStatus.won.value
    assert context["lead"]["source"] == list(LeadSource)[0].value
    assert context["lead"]["score"] == 42
    assert context["lead"]["budget"] == 1500.5
    assert context["lead"]["custom_data"] == {"tier": "gold"}


def test_lead_events_carry_the_plain_source_value():
    """`str()` of the source enum is "LeadSource.manual" on Python 3.11+,
    which no condition on the source could ever match."""
    service = pathlib.Path(__file__).resolve().parents[2] / "src/app/core/leads/service.py"
    assert "str(lead.source)" not in service.read_text(encoding="utf-8")
