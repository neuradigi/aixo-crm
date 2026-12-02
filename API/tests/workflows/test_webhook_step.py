"""Call webhook (`tasks/workflow-builder-contract` step 15, D15): POST only,
headers as name / value rows, and the URL and header values are only for
people with `workflows.webhooks` — hidden from everyone else, left out of
exports and clones, and any save touching a webhook step needs it."""

from __future__ import annotations

import copy
import uuid

import pytest

from src.app.core.permissions.models import Permission, RolePermission
from src.app.core.workflows import service as workflows_service
from src.app.core.workflows.actions import flow_control
from src.app.core.workflows.exceptions import InvalidGraph, StepPermissionDenied
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.permissions import PERM_WEBHOOKS
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowCreate, WorkflowGraph
from tests.test_conversation_assignee_scope import _make_org

_WEBHOOK = {
    "url": "https://hooks.example.com/crm",
    "body_template": '{"id": "{{contact.id}}"}',
    "headers": [{"name": "X-Api-Key", "value": "s3cret"}],
}


@pytest.fixture(autouse=True)
def _flow_actions():
    flow_control.register()


def _graph(config: dict) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(id="t1", type="trigger", config={"event_type": "lead.created"}),
            GraphNode(id="w1", type=flow_control.WEBHOOK_TYPE, config=config),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="w1")],
    )


async def _grant_webhooks(test_db, role_id: uuid.UUID) -> None:
    permission = Permission(key=PERM_WEBHOOKS, module="workflows")
    test_db.add(permission)
    await test_db.flush()
    test_db.add(RolePermission(role_id=role_id, permission_id=permission.id))
    await test_db.commit()


# --- the step's settings (no DB) --------------------------------------------------


def test_a_complete_webhook_goes_live_with_the_default_success_codes():
    validate_graph(_graph(_WEBHOOK), live=True)
    parsed = flow_control.CallWebhookConfig.model_validate(_WEBHOOK)
    assert parsed.expected_status_codes == [200, 201, 202, 204]


@pytest.mark.parametrize(
    "change",
    [
        {"method": "GET"},
        {"url": "http://hooks.example.com/crm"},
        {"headers": [{"name": "Host", "value": "internal"}]},
        {"headers": [{"name": "Proxy-Authorization", "value": "x"}]},
        {"headers": [{"name": "Bad Name", "value": "x"}]},
        {"headers": [{"name": "X-A", "value": "1"}, {"name": "x-a", "value": "2"}]},
        {"headers": {"X-Api-Key": "s3cret"}},
        {"expected_status_codes": "200,201"},
        {"expected_status_codes": [700]},
        {"body": "{}"},
    ],
)
def test_webhook_settings_the_engine_doesnt_take_are_refused(change):
    with pytest.raises(InvalidGraph):
        validate_graph(_graph({**_WEBHOOK, **change}))


def test_a_header_value_with_a_line_break_is_refused():
    with pytest.raises(InvalidGraph):
        validate_graph(_graph({**_WEBHOOK, "headers": [{"name": "X-A", "value": "a\r\nHost: b"}]}))


def test_header_rows_and_the_old_map_are_both_sent():
    rows = [{"name": "X-A", "value": "1"}]
    assert flow_control._clean_webhook_headers(rows) == {"X-A": "1"}
    assert flow_control._clean_webhook_headers({"X-A": "1"}) == {"X-A": "1"}
    assert flow_control._clean_webhook_headers([{"name": "Host", "value": "x"}]) is None


# --- hiding the URL and header values ----------------------------------------------


def test_hiding_keeps_the_header_names_and_leaves_the_saved_graph_alone():
    graph = _graph(_WEBHOOK).model_dump()
    before = copy.deepcopy(graph)

    hidden = flow_control.hide_webhook_secrets(graph)

    config = next(n for n in hidden["nodes"] if n["id"] == "w1")["config"]
    assert config == {
        "body_template": _WEBHOOK["body_template"],
        "headers": [{"name": "X-Api-Key"}],
    }
    assert graph == before
    # A hidden step still saves as a draft, but can't go live until refilled.
    validate_graph(WorkflowGraph.model_validate(hidden))
    with pytest.raises(InvalidGraph):
        validate_graph(WorkflowGraph.model_validate(hidden), live=True)


@pytest.mark.asyncio
async def test_saving_a_webhook_step_needs_the_webhook_permission(test_db):
    org_id, role_id = await _make_org()
    payload = WorkflowCreate(name="Push to ERP", graph=_graph(_WEBHOOK))

    with pytest.raises(StepPermissionDenied):
        await workflows_service.create_workflow(
            test_db, org_id=org_id, user_id=None, payload=payload, caller_role_id=role_id
        )
    await test_db.rollback()

    await _grant_webhooks(test_db, role_id)
    workflow = await workflows_service.create_workflow(
        test_db, org_id=org_id, user_id=None, payload=payload, caller_role_id=role_id
    )
    assert await workflows_service.can_see_webhooks(test_db, role_id=role_id)

    exported = await workflows_service.export_workflow(
        test_db, org_id=org_id, workflow_id=workflow.id
    )
    config = next(n for n in exported["graph"]["nodes"] if n["id"] == "w1")["config"]
    assert "url" not in config
    assert config["headers"] == [{"name": "X-Api-Key"}]
