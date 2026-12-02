"""The fields a trigger / If-else condition can test, and their value lists
(`tasks/workflow-builder-contract` step 7a) — the Automations catalogue reused
through its service, served under `/workflows/condition-fields`."""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text as sql_text

from src.app.core.events.conditions import evaluate, validate
from src.app.core.workflows import service as workflows_service
from src.app.core.workflows.exceptions import ConditionFieldNotFound
from src.app.core.workflows.router import _workflow_http_map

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


async def test_lead_created_offers_its_payload_fields(test_db, org_id):
    fields = {
        f["path"]: f
        for f in await workflows_service.list_condition_fields(
            test_db, org_id=org_id, event_type="lead.created"
        )
    }

    assert fields["source"]["type"] == "enum"
    assert fields["lead.pipeline_stage"]["type"] == "enum"
    assert fields["contact.email"]["type"] == "text"
    assert all(f["label"] and f["group"] for f in fields.values())


async def test_an_event_without_a_catalogue_entry_has_no_fields(test_db, org_id):
    assert (
        await workflows_service.list_condition_fields(
            test_db, org_id=org_id, event_type="custom.never_defined"
        )
        == []
    )


async def test_a_list_field_returns_its_values(test_db, org_id):
    options = await workflows_service.list_condition_field_values(
        test_db, org_id=org_id, event_type="lead.created", field="source"
    )

    assert options
    assert all(set(option) == {"value", "label"} for option in options)


async def test_a_field_without_a_value_list_returns_none(test_db, org_id):
    assert (
        await workflows_service.list_condition_field_values(
            test_db, org_id=org_id, event_type="lead.created", field="contact.email"
        )
        == []
    )


async def test_an_unknown_field_is_a_404(test_db, org_id):
    with pytest.raises(ConditionFieldNotFound) as exc:
        await workflows_service.list_condition_field_values(
            test_db, org_id=org_id, event_type="lead.created", field="lead.nope"
        )
    assert _workflow_http_map(exc.value).status_code == 404


def test_the_builder_shape_is_the_engine_shape():
    """What the shared condition builder saves — `all`/`any` of leaves,
    "is empty" as `is_null`, "is not empty" as `not is_null` — is valid
    engine AST and evaluates against the event payload."""
    conditions = {
        "all": [
            {"path": "source", "op": "in", "value": ["web_form", "paid_ad"]},
            {"not": {"op": "is_null", "path": "contact.email"}},
            {"path": "lead.budget", "op": "gte", "value": 1000},
        ]
    }
    validate(conditions)

    payload = {"source": "web_form", "contact": {"email": "a@b.co"}, "lead": {"budget": 5000}}
    assert evaluate(conditions, payload) is True
    assert evaluate(conditions, {**payload, "contact": {"email": None}}) is False
