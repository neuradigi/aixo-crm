"""Update field and Move stage (`tasks/workflow-builder-contract` step 12):
Update field sets one of the record's own fields or one of the company's
custom fields, with a value that fits the field; Move stage picks a stage of
the company's leads pipeline, with a reason when it's a Lost stage."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from src.app.core.custom_fields.models import CustomFieldDefinition, FieldSource, FieldType
from src.app.core.leads.models import Lead
from src.app.core.workflows import service as workflows_service
from src.app.core.workflows.actions import records as records_module
from src.app.core.workflows.exceptions import InvalidGraph
from src.app.core.workflows.graph import validate_graph
from src.app.core.workflows.graph_service import validate_graph_with_db
from src.app.core.workflows.schemas import GraphEdge, GraphNode, WorkflowGraph
from tests.test_conversation_assignee_scope import _make_org
from tests.test_leads_crud import _seed_leads_pipeline
from tests.workflows.test_record_actions import _make_contact, _make_lead, _run_for, _run_step

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _record_actions():
    records_module.register()


def _graph(node_type: str, config: dict) -> WorkflowGraph:
    return WorkflowGraph(
        nodes=[
            GraphNode(id="t1", type="trigger", config={"event_type": "lead.created"}),
            GraphNode(id="n1", type=node_type, config=config),
        ],
        edges=[GraphEdge(id="e1", source="t1", target="n1")],
    )


async def _define(test_db, org_id, entity, key, field_type, choices=None) -> None:
    test_db.add(
        CustomFieldDefinition(
            org_id=org_id,
            entity_type=entity,
            field_key=key,
            field_label=key.replace("_", " ").title(),
            field_type=field_type,
            options={"choices": choices} if choices else None,
            source=FieldSource.user,
        )
    )
    await test_db.commit()


# --- the step's settings (no DB) --------------------------------------------------


@pytest.mark.parametrize(
    "config",
    [
        {"field_path": "tags", "value": "vip"},
        {"field_path": "assigned_to_id", "value": str(uuid.uuid4())},
        {"field_path": "email", "value": "not-an-email"},
        {"field_path": "full_name", "value": 5},
        {"field_key": "email", "value": "a@b.co"},
        {"field_path": "email", "value": "a@b.co", "value_source": "literal"},
    ],
)
async def test_contact_fields_a_workflow_cant_set_are_refused(config):
    with pytest.raises(InvalidGraph):
        validate_graph(_graph("record.update_contact_field", config))


async def test_a_variable_fits_a_text_field_but_not_a_number():
    text = {"field_path": "full_name", "value": "{{trigger_payload.name}}"}
    validate_graph(_graph("record.update_contact_field", text), live=True)
    with pytest.raises(InvalidGraph):
        number = {"field_path": "budget", "value": "{{trigger_payload.budget}}"}
        validate_graph(_graph("record.update_lead_field", number), live=True)


async def test_a_half_built_step_saves_as_a_draft_only():
    half = {"field_path": "custom_data.callback_slot"}
    validate_graph(_graph("record.update_lead_field", half))
    with pytest.raises(InvalidGraph):
        validate_graph(_graph("record.update_lead_field", half), live=True)


async def test_other_needs_words():
    with pytest.raises(InvalidGraph):
        other = {"pipeline_stage": "lost", "lost_reason": "other"}
        validate_graph(_graph("record.update_lead_stage", other))


# --- going live: the company's custom fields and stages --------------------------


async def test_going_live_checks_the_custom_field_and_its_value(test_db):
    org_id, _ = await _make_org()
    other_org, _ = await _make_org()
    await _define(test_db, org_id, "lead", "budget_band", FieldType.select, ["low", "high"])
    await _define(test_db, org_id, "lead", "visits", FieldType.number)
    await _define(test_db, other_org, "lead", "theirs", FieldType.text)

    async def go_live(config: dict) -> None:
        graph = _graph("record.update_lead_field", config)
        await validate_graph_with_db(test_db, org_id=org_id, graph=graph, live=True)

    await go_live({"field_path": "custom_data.budget_band", "value": "high"})
    await go_live({"field_path": "custom_data.visits", "value": 3})
    for config, problem in [
        ({"field_path": "custom_data.theirs", "value": "x"}, "field_path: not found"),
        ({"field_path": "custom_data.budget_band", "value": "medium"}, "not one of the"),
        ({"field_path": "custom_data.visits", "value": "three"}, "expected number"),
    ]:
        with pytest.raises(InvalidGraph) as exc:
            await go_live(config)
        assert problem in exc.value.reason


async def test_going_live_checks_the_stage_and_the_lost_reason(test_db):
    org_id, _ = await _make_org()
    await _seed_leads_pipeline(org_id)

    async def go_live(config: dict) -> None:
        graph = _graph("record.update_lead_stage", config)
        await validate_graph_with_db(test_db, org_id=org_id, graph=graph, live=True)

    await go_live({"pipeline_stage": "qualified"})
    await go_live({"pipeline_stage": "lost", "lost_reason": "price"})
    for config, problem in [
        ({"pipeline_stage": "negotiation"}, "pipeline_stage: not found"),
        ({"pipeline_stage": "lost"}, "lost_reason: moving to 'Lost' needs a reason"),
    ]:
        with pytest.raises(InvalidGraph) as exc:
            await go_live(config)
        assert problem in exc.value.reason


async def test_the_pickers_list_the_companys_fields_and_stages(test_db):
    org_id, _ = await _make_org()
    other_org, _ = await _make_org()
    await _seed_leads_pipeline(org_id)
    await _define(test_db, org_id, "contact", "visa_type", FieldType.select, ["work", "study"])
    await _define(test_db, other_org, "contact", "theirs", FieldType.text)

    fields = await workflows_service.list_record_fields(test_db, org_id=org_id, entity="contact")
    stages = await workflows_service.list_lead_stages(test_db, org_id=org_id)

    paths = [f["path"] for f in fields]
    assert paths == ["full_name", "email", "phone", "source", "custom_data.visa_type"]
    assert fields[-1]["choices"] == ["work", "study"]
    assert [(s["key"], s["is_lost"]) for s in stages] == [
        ("new", False),
        ("qualified", False),
        ("won", False),
        ("lost", True),
    ]


# --- running ------------------------------------------------------------------------


async def test_moving_to_lost_keeps_the_written_reason(test_db):
    org_id, _ = await _make_org()
    await _seed_leads_pipeline(org_id)
    contact_id = await _make_contact(test_db, org_id=org_id)
    lead = await _make_lead(test_db, org_id=org_id, contact_id=contact_id)
    lead_id = lead.id
    node = {
        "id": "us",
        "type": "record.update_lead_stage",
        "config": {
            "pipeline_stage": "lost",
            "lost_reason": "other",
            "lost_reason_other": "Bought abroad",
            "lead_id": str(lead_id),
        },
    }

    result = await _run_step(test_db, org_id, node, _run_for(org_id, contact_id=contact_id))

    assert result.skip_reason is None
    test_db.expire_all()
    moved = (await test_db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one()
    assert (moved.pipeline_stage, moved.lost_reason, moved.lost_reason_other) == (
        "lost",
        "other",
        "Bought abroad",
    )
