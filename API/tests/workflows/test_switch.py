"""Switch with one exit per case (`tasks/workflow-builder-contract` step 8):
`BranchSwitchConfig` is the step's contract, every exit must belong to a case
(or `default`), and the value is read like If/else — trigger field paths
against the run's current lead / contact."""

from __future__ import annotations

import pytest

from src.app.core.workflows.actions import flow_control
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowGraph


@pytest.fixture(autouse=True)
def _flow_steps_registered():
    flow_control.register()


def _switch(config: dict, exits: tuple[str, ...] = ("won", "default")) -> WorkflowGraph:
    nodes = [
        GraphNode(id="t1", type="trigger", config={"event_type": "lead.status_changed"}),
        GraphNode(id="sw", type="branch.switch", config=config),
    ]
    edges = [GraphEdge(id="e0", source="t1", target="sw")]
    for exit_label in exits:
        nodes.append(GraphNode(id=f"end-{exit_label}", type="flow.end", config={}))
        edges.append(
            GraphEdge(
                id=f"e-{exit_label}", source="sw", target=f"end-{exit_label}", label=exit_label
            )
        )
    return WorkflowGraph(nodes=nodes, edges=edges)


_BY_STATUS = {"path": "lead.status", "branches": [{"label": "won", "value": "won"}]}


# --- the step's contract ----------------------------------------------------------


def test_what_the_editor_saves_goes_live():
    validate_graph(_switch(_BY_STATUS), live=True)


def test_built_ins_keep_their_display_name_in_config():
    """Graphs saved before the name moved onto the node still carry
    `config.label`; it isn't a setting, so it doesn't fail the step."""
    validate_graph(_switch({**_BY_STATUS, "label": "By status"}), live=True)


def test_a_draft_may_wait_for_its_cases_but_live_may_not():
    half_built = _switch({"path": "lead.status"}, exits=("default",))
    validate_graph(half_built)

    with pytest.raises(InvalidGraph, match="branches"):
        validate_graph(half_built, live=True)


@pytest.mark.parametrize(
    ("branches", "needle"),
    [
        ([{"label": "won", "value": "won"}, {"label": "won", "value": "lost"}], "same exit name"),
        ([{"label": "default", "value": "x"}], "default"),
    ],
)
def test_case_exits_must_be_distinct_and_not_default(branches, needle):
    with pytest.raises(InvalidGraph, match=needle):
        validate_graph(_switch({"path": "lead.status", "branches": branches}, exits=("default",)))


def test_an_exit_no_case_uses_is_refused():
    with pytest.raises(InvalidGraph, match="exit 'lost' that none of its cases use"):
        validate_graph(_switch(_BY_STATUS, exits=("won", "lost", "default")))


# --- what the switch reads -----------------------------------------------------------


async def _exit(config: dict, context: dict) -> str:
    result = await flow_control._switch_handler(
        None, run=None, step_run=None, node={"config": config}, context=context
    )
    return result.next_edge_label


async def test_the_current_lead_picks_the_case():
    payload = {"to_status": "won", "lead": {"status": "new", "score": 10}}
    context = {"trigger_payload": payload, "lead": {**payload["lead"], "status": "won"}}

    assert await _exit(_BY_STATUS, context) == "won"
    assert (
        await _exit(
            {"path": "to_status", "branches": [{"label": "closed", "value": "won"}]}, context
        )
        == "closed"
    )
    assert (
        await _exit({"path": "lead.score", "branches": [{"label": "10", "value": 10}]}, context)
        == "10"
    )


async def test_no_matching_case_takes_default():
    context = {"trigger_payload": {"lead": {"status": "lost"}}, "lead": {"status": "lost"}}

    assert await _exit(_BY_STATUS, context) == "default"
    assert await _exit({"path": "lead.missing", "branches": _BY_STATUS["branches"]}, context) == (
        "default"
    )
