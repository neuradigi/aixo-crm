"""Every id a step holds belongs to the company (`tasks/workflow-builder-contract`
step 4a, D4): config fields typed with an id kind are found without a hand-kept
list, checked with one query per kind when a workflow goes live, and left alone
by drafts."""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio

from src.app.core.workflows.actions import (
    ActionConfig,
    IdKind,
    RoleId,
    TemplateId,
    UserId,
    WorkflowId,
    iter_org_refs,
    register_action,
    unregister_action,
)
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph_service import ID_FILTERS, validate_graph_with_db
from src.app.core.workflows.models import Workflow, WorkflowStatus
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowGraph
from tests.test_conversation_assignee_scope import _make_member, _make_org
from tests.workflows.test_service import _seed_template


class _Row(ActionConfig):
    owner: UserId


class _RefsConfig(ActionConfig):
    user: UserId | None = None
    roles: list[RoleId] = []
    workflow: WorkflowId | None = None
    template: TemplateId | None = None
    rows: list[_Row] = []
    note: str | None = None


@pytest.fixture(autouse=True)
def _refs_action():
    register_action("test.refs", lambda: object(), config_model=_RefsConfig)
    yield
    unregister_action("test.refs")


def _graph(config: dict) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(id="t1", type="trigger", config={"event_type": "lead.created"}),
            GraphNode(id="n1", type="test.refs", config=config),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="n1")],
    )


# --- finding ids -------------------------------------------------------------------


def test_finds_single_optional_list_and_nested_ids():
    a, b, c, d = (uuid.uuid4() for _ in range(4))
    config = _RefsConfig(user=a, roles=[b], rows=[_Row(owner=c)], template=d, note="x")

    assert list(iter_org_refs(config)) == [
        ("user", IdKind.user, a),
        ("roles[0]", IdKind.role, b),
        ("template", IdKind.template, d),
        ("rows[0].owner", IdKind.user, c),
    ]


def test_every_id_kind_has_an_org_filter():
    assert set(ID_FILTERS) == set(IdKind)


# --- checking them against the org ----------------------------------------------------


async def _ids_in(test_db) -> tuple[uuid.UUID, dict[str, str]]:
    """A fresh org with a member user, a role, a workflow and a template."""
    org_id, role_id = await _make_org()
    user_uuid = await _make_member(org_id, role_id)
    template_id = await _seed_template(test_db, org_id=org_id)
    workflow = Workflow(
        org_id=org_id,
        name=f"WF-{uuid.uuid4().hex[:6]}",
        status=WorkflowStatus.draft,
        current_version=1,
        graph={"nodes": [], "edges": []},
        enabled_event_types=["lead.created"],
    )
    test_db.add(workflow)
    await test_db.commit()
    return org_id, {
        "user": str(user_uuid),
        "role": str(role_id),
        "workflow": str(workflow.id),
        "template": str(template_id),
    }


def _config(ids: dict[str, str]) -> dict:
    return {
        "user": ids["user"],
        "roles": [ids["role"]],
        "workflow": ids["workflow"],
        "template": ids["template"],
        "rows": [{"owner": ids["user"]}],
    }


@pytest_asyncio.fixture
async def orgs(test_db):
    home, home_ids = await _ids_in(test_db)
    _, other_ids = await _ids_in(test_db)
    return home, home_ids, other_ids


@pytest.mark.asyncio
async def test_live_save_accepts_ids_of_the_org(test_db, orgs):
    home, home_ids, _ = orgs
    await validate_graph_with_db(test_db, org_id=home, graph=_graph(_config(home_ids)), live=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("swap", "field"),
    [
        ("user", "user"),
        ("role", "roles[0]"),
        ("workflow", "workflow"),
        ("template", "template"),
        ("row_owner", "rows[0].owner"),
    ],
)
async def test_live_save_rejects_an_id_from_another_org(test_db, orgs, swap, field):
    home, home_ids, other_ids = orgs
    config = _config(home_ids)
    if swap == "row_owner":
        config["rows"] = [{"owner": other_ids["user"]}]
    elif swap == "role":
        config["roles"] = [other_ids["role"]]
    else:
        config[swap] = other_ids[swap]

    with pytest.raises(InvalidGraph) as exc:
        await validate_graph_with_db(test_db, org_id=home, graph=_graph(config), live=True)
    assert exc.value.reason == f"node 'n1' ('test.refs') {field}: not found in this organization"


@pytest.mark.asyncio
async def test_drafts_keep_ids_that_are_gone(test_db, orgs):
    """A draft may hold someone who left or a deleted template — it
    just can't go live until the step is fixed."""
    home, _, other_ids = orgs
    await validate_graph_with_db(test_db, org_id=home, graph=_graph(_config(other_ids)))
