"""The engine owns each step's contract (`tasks/workflow-builder-contract`
step 1): config models checked in two tiers, availability, per-step
permissions, and the `action-types` list the canvas is driven by."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from src.app.core.workflows import service as workflows_service
from src.app.core.workflows.actions import (
    ActionConfig,
    _clear_registry_for_tests,
    _register_builtins,
    register_action,
)
from src.app.core.workflows.exceptions import InvalidGraph, StepPermissionDenied
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.graph_service import validate_graph_with_db
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowGraph


class _NotifyConfig(ActionConfig):
    target: str
    count: int = 1


@pytest.fixture(autouse=True)
def _registry():
    _clear_registry_for_tests()
    _register_builtins()
    register_action("test.modelled", lambda: object(), config_model=_NotifyConfig)
    register_action(
        "test.unavailable",
        lambda: object(),
        available=False,
        unavailable_reason="needs a connection first",
    )
    register_action("test.gated", lambda: object(), required_permission="workflows.webhooks")
    register_action("send.email", lambda: object())
    yield
    _clear_registry_for_tests()
    _register_builtins()


def _graph(node_type: str, config: dict | None = None) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(id="t1", type="trigger", config={"event_type": "lead.created"}),
            GraphNode(id="n1", type=node_type, label="Step", config=config or {}),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="n1")],
    )


# --- config models: two tiers ------------------------------------------------


def test_draft_accepts_missing_values_but_live_does_not():
    validate_graph(_graph("test.modelled", {}))

    with pytest.raises(InvalidGraph) as exc:
        validate_graph(_graph("test.modelled", {}), live=True)
    assert "target" in exc.value.reason

    validate_graph(_graph("test.modelled", {"target": "a"}), live=True)


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize(
    ("config", "needle"),
    [({"target": "a", "bogus": 1}, "bogus"), ({"target": "a", "count": "many"}, "count")],
)
def test_unknown_keys_and_wrong_types_fail_in_both_tiers(live, config, needle):
    with pytest.raises(InvalidGraph) as exc:
        validate_graph(_graph("test.modelled", config), live=live)
    assert needle in exc.value.reason


# --- availability + unknown types ----------------------------------------------


def test_unavailable_step_saves_as_draft_but_cannot_go_live():
    validate_graph(_graph("test.unavailable"))

    with pytest.raises(InvalidGraph) as exc:
        validate_graph(_graph("test.unavailable"), live=True)
    assert "needs a connection first" in exc.value.reason


def test_unknown_step_saves_as_draft_but_cannot_go_live():
    validate_graph(_graph("tag.add"))

    with pytest.raises(InvalidGraph):
        validate_graph(_graph("tag.add"), live=True)


@pytest.mark.asyncio
async def test_send_without_template_is_only_an_error_when_live():
    # Neither tier reaches the template query when no id is present.
    await validate_graph_with_db(None, org_id=uuid.uuid4(), graph=_graph("send.email"))

    with pytest.raises(InvalidGraph):
        await validate_graph_with_db(
            None, org_id=uuid.uuid4(), graph=_graph("send.email"), live=True
        )


# --- per-step permissions ---------------------------------------------------------


def _permissions(granted: set[str]):
    async def _has(_session, _role_id, key):
        return key in granted

    return _has


@pytest.mark.asyncio
async def test_live_graph_needs_the_permission_of_every_gated_step(monkeypatch):
    monkeypatch.setattr(workflows_service, "role_has_permission", _permissions(set()))

    with pytest.raises(StepPermissionDenied) as exc:
        await workflows_service._ensure_step_permissions(
            None, graph=_graph("test.gated"), caller_role_id=uuid.uuid4()
        )
    assert exc.value.permission == "workflows.webhooks"

    monkeypatch.setattr(
        workflows_service, "role_has_permission", _permissions({"workflows.webhooks"})
    )
    await workflows_service._ensure_step_permissions(
        None, graph=_graph("test.gated"), caller_role_id=uuid.uuid4()
    )


@pytest.mark.asyncio
async def test_system_callers_skip_the_permission_check(monkeypatch):
    monkeypatch.setattr(workflows_service, "role_has_permission", _permissions(set()))

    await workflows_service._ensure_step_permissions(
        None, graph=_graph("test.gated"), caller_role_id=None
    )


# --- action-types --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_action_types_report_availability_permission_and_defaults(monkeypatch):
    monkeypatch.setattr(workflows_service, "role_has_permission", _permissions(set()))

    rows = {
        row["type"]: row
        for row in await workflows_service.list_action_types(None, caller_role_id=uuid.uuid4())
    }

    assert rows["test.modelled"] == {
        "type": "test.modelled",
        "available": True,
        "unavailable_reason": None,
        "permitted": True,
        "default_config": {"count": 1},
    }
    assert rows["test.unavailable"]["available"] is False
    assert rows["test.unavailable"]["unavailable_reason"] == "needs a connection first"
    assert rows["test.gated"]["permitted"] is False
    assert "trigger" in rows


# --- "Needs attention" -------------------------------------------------------------


def test_live_issue_names_what_blocks_going_live():
    ok = SimpleNamespace(
        graph=_graph("test.modelled", {"target": "a"}).model_dump(), goal_node_id=None
    )
    blocked = SimpleNamespace(graph=_graph("test.unavailable").model_dump(), goal_node_id=None)
    unreadable = SimpleNamespace(graph={"nodes": "nope"}, goal_node_id=None)

    assert workflows_service.live_issue(ok) is None
    assert "needs a connection first" in workflows_service.live_issue(blocked)
    assert workflows_service.live_issue(unreadable) == "The workflow's steps couldn't be read."
