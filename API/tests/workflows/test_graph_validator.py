"""Pin tests for the Step-2 graph validator.

Covers the 10 checks documented in :mod:`core.workflows.graph`:

  * Valid trigger+send graph passes.
  * Missing trigger → InvalidGraph.
  * Two triggers → InvalidGraph.
  * Trigger missing event_type → InvalidGraph.
  * Edge with unknown source / target → InvalidGraph (also rejected
    by Pydantic, but the validator double-checks for dict-built
    graphs).
  * Cycle → InvalidGraph.
  * Orphan node → InvalidGraph.
  * Branch node with no labelled outbound edges → InvalidGraph.
  * Wait timing (both spellings): 1 minute – 30 days, required live.
  * Goal node missing from graph → InvalidGraph.
"""

from __future__ import annotations

import pytest

from src.app.core.workflows.actions import (
    _clear_registry_for_tests,
    register_action,
)
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.schemas import (
    GraphEdge,
    GraphNode,
    WorkflowGraph,
)


@pytest.fixture(autouse=True)
def _isolate_registry():
    """Wipe + reseed the registry between cases. Steps 7-11 will
    register the real Send / Record / Routing handlers; for the
    validator tests we register a no-op factory for ``send.email``
    so the action-registry check passes."""
    _clear_registry_for_tests()
    register_action("send.email", lambda: object())
    yield
    _clear_registry_for_tests()


def _valid_trigger_send_graph() -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(
                id="t1",
                type="trigger.lead_created",
                config={"event_type": "lead.created"},
            ),
            GraphNode(
                id="s1",
                type="send.email",
                config={"template_id": "00000000-0000-0000-0000-000000000001"},
            ),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="s1")],
    )


def test_valid_graph_passes():
    graph = _valid_trigger_send_graph()
    validate_graph(graph)  # no raise


def test_missing_trigger_rejected():
    graph = WorkflowGraph(
        nodes=[
            GraphNode(
                id="s1",
                type="send.email",
                config={"template_id": "00000000-0000-0000-0000-000000000001"},
            )
        ],
        edges=[],
    )
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph)
    assert "trigger" in exc.value.reason.lower()


def test_two_triggers_rejected():
    graph = WorkflowGraph(
        nodes=[
            GraphNode(
                id="t1",
                type="trigger.lead_created",
                config={"event_type": "lead.created"},
            ),
            GraphNode(
                id="t2",
                type="trigger.lead_status_changed",
                config={"event_type": "lead.status_changed"},
            ),
        ],
        edges=[],
    )
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph)
    assert "exactly one trigger" in exc.value.reason


def test_trigger_missing_event_type_rejected():
    graph = WorkflowGraph(
        nodes=[
            GraphNode(
                id="t1",
                type="trigger.lead_created",
                config={},
            ),
        ],
        edges=[],
    )
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph)
    assert "event_type" in exc.value.reason


def test_cycle_rejected():
    """A simple A → B → A cycle (no wait-back-edge) must be
    refused. Kahn's algorithm leaves visited_count < total when a
    cycle is present."""
    # Build the cycle via raw dicts so Pydantic's structural
    # checks don't intercept it (every edge references a real node).
    graph_dict = {
        "nodes": [
            {
                "id": "t1",
                "type": "trigger.lead_created",
                "position": {"x": 0, "y": 0},
                "config": {"event_type": "lead.created"},
            },
            {
                "id": "a",
                "type": "send.email",
                "position": {"x": 0, "y": 0},
                "config": {"template_id": "00000000-0000-0000-0000-000000000001"},
            },
            {
                "id": "b",
                "type": "send.email",
                "position": {"x": 0, "y": 0},
                "config": {"template_id": "00000000-0000-0000-0000-000000000001"},
            },
        ],
        "edges": [
            {"id": "e1", "source": "t1", "target": "a"},
            {"id": "e2", "source": "a", "target": "b"},
            {"id": "e3", "source": "b", "target": "a"},  # cycle
        ],
    }
    graph = WorkflowGraph.model_validate(graph_dict)
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph)
    assert "cycle" in exc.value.reason.lower()


def test_orphan_node_rejected():
    """A send node with no inbound edge from the trigger is
    unreachable + must be rejected."""
    graph = WorkflowGraph(
        nodes=[
            GraphNode(
                id="t1",
                type="trigger.lead_created",
                config={"event_type": "lead.created"},
            ),
            GraphNode(
                id="reached",
                type="send.email",
                config={"template_id": "00000000-0000-0000-0000-000000000001"},
            ),
            GraphNode(
                id="orphan",
                type="send.email",
                config={"template_id": "00000000-0000-0000-0000-000000000001"},
            ),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="reached")],
    )
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph)
    assert "unreachable" in exc.value.reason.lower()


def test_branch_without_labelled_edges_rejected():
    """An ``if`` branch node MUST emit at least one outbound edge
    with a non-empty label (e.g. ``yes`` / ``no``)."""
    graph = WorkflowGraph(
        nodes=[
            GraphNode(
                id="t1",
                type="trigger.lead_created",
                config={"event_type": "lead.created"},
            ),
            GraphNode(
                id="br",
                type="branch.if",
                config={},
            ),
            GraphNode(
                id="s1",
                type="send.email",
                config={"template_id": "00000000-0000-0000-0000-000000000001"},
            ),
        ],
        edges=[
            GraphEdge(id="e1", source="t1", target="br"),
            # Unlabelled outbound — refused.
            GraphEdge(id="e2", source="br", target="s1"),
        ],
    )
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph)
    assert "branch" in exc.value.reason.lower()


def _wait_graph(node_type: str, config: dict) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(
                id="t1",
                type="trigger.lead_created",
                config={"event_type": "lead.created"},
            ),
            GraphNode(id="w1", type=node_type, config=config),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="w1")],
    )


@pytest.mark.parametrize(
    ("node_type", "key"),
    [
        ("flow.wait", "delay_seconds"),
        ("flow_control.wait", "delay_seconds"),
        ("flow.wait_for_event", "max_wait_seconds"),
        ("flow_control.wait_for_event", "max_wait_seconds"),
    ],
)
@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("bad", [30, 31 * 24 * 60 * 60, 90.5, "3600", True])
def test_wait_out_of_range_or_malformed_rejected_in_both_tiers(node_type, key, live, bad):
    register_action(node_type, lambda: object())
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(_wait_graph(node_type, {key: bad}), live=live)
    assert "w1" in exc.value.reason


def test_wait_without_duration_saves_as_draft_but_not_live():
    register_action("flow_control.wait", lambda: object())
    graph = _wait_graph("flow_control.wait", {})
    validate_graph(graph, live=False)
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph, live=True)
    assert "no duration" in exc.value.reason


def test_wait_with_valid_duration_passes_live():
    register_action("flow_control.wait", lambda: object())
    validate_graph(
        _wait_graph("flow_control.wait", {"amount": 1, "unit": "hours", "delay_seconds": 3600}),
        live=True,
    )


def test_wait_modes_are_checked_with_the_tiers():
    register_action("flow_control.wait", lambda: object())
    draft_ok = _wait_graph("flow_control.wait", {"mode": "days_at_time"})
    validate_graph(draft_ok, live=False)
    with pytest.raises(InvalidGraph):
        validate_graph(draft_ok, live=True)
    validate_graph(
        _wait_graph("flow_control.wait", {"mode": "days_at_time", "days": 3, "at_time": "10:00"}),
        live=True,
    )
    for bad in ({"mode": "weekly"}, {"mode": "days_at_time", "at_time": "10am"}):
        with pytest.raises(InvalidGraph):
            validate_graph(_wait_graph("flow_control.wait", bad), live=False)


def test_two_goal_steps_rejected():
    graph = _valid_trigger_send_graph()
    for goal_id in ("g1", "g2"):
        graph.nodes.append(GraphNode(id=goal_id, type="flow_control.goal", config={}))
        graph.edges.append(GraphEdge(id=f"e-{goal_id}", source="t1", target=goal_id))
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph)
    assert exc.value.reason == "A workflow can have only one Goal step."


def test_unknown_action_type_rejected_when_live():
    """A node whose action type isn't on the registry can't go live —
    catches typos and outdated step names before publish."""
    _clear_registry_for_tests()  # Clear send.email registration.
    graph = _valid_trigger_send_graph()
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph, live=True)
    assert "unknown action type" in exc.value.reason.lower()


def test_unknown_action_type_allowed_in_a_draft():
    """A draft still saves with a step the engine doesn't know, so
    autosave never loses a half-built workflow."""
    _clear_registry_for_tests()
    validate_graph(_valid_trigger_send_graph())


def _wait_for_reply_graph(timeout_target: str) -> WorkflowGraph:
    """send → wait for a reply → (event_received: a) / (timeout: ``timeout_target``)."""
    template = {"template_id": "00000000-0000-0000-0000-000000000001"}
    return WorkflowGraph.model_validate(
        {
            "nodes": [
                {"id": "t1", "type": "trigger", "config": {"event_type": "lead.created"}},
                {"id": "s1", "type": "send.email", "config": template},
                {
                    "id": "w1",
                    "type": "flow_control.wait_for_event",
                    "config": {
                        "event_type": "whatsapp.message_received",
                        "max_wait_seconds": 3600,
                    },
                },
                {"id": "a", "type": "send.email", "config": template},
                {"id": "b", "type": "send.email", "config": template},
            ],
            "edges": [
                {"id": "e1", "source": "t1", "target": "s1"},
                {"id": "e2", "source": "s1", "target": "w1"},
                {"id": "e3", "source": "w1", "target": "a", "label": "event_received"},
                {"id": "e4", "source": "w1", "target": timeout_target, "label": "timeout"},
            ],
        }
    )


def test_wait_timeout_exit_to_a_new_step_is_reachable():
    """"Wait for reply, if no reply do X": the timeout exit leads
    forward, so its step is reachable and not a cycle."""
    graph = _wait_for_reply_graph("b")
    validate_graph(graph)


def test_wait_timeout_exit_may_loop_back():
    """"Ask again": a timeout exit back to an earlier step is the one
    allowed cycle (step b is then truly unreachable — drop it)."""
    graph = _wait_for_reply_graph("s1")
    graph = WorkflowGraph.model_validate(
        {
            "nodes": [n.model_dump() for n in graph.nodes if n.id != "b"],
            "edges": [e.model_dump() for e in graph.edges],
        }
    )
    validate_graph(graph)


def test_trigger_nothing_publishes_refused_when_live():
    graph = _valid_trigger_send_graph()
    graph.nodes[0].config["event_type"] = "quote.sent"
    validate_graph(graph)  # a draft may sit on it
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(graph, live=True)
    assert "would never start" in exc.value.reason
