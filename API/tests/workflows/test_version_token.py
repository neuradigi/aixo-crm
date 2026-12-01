"""Saves can't overwrite each other (`tasks/workflow-builder-contract` step 6a,
D11): update, activate and rollback carry the version they're based on; a stale
one is refused with 409 and the version that's saved now. A folder move needs no
version — it can't overwrite anyone's steps."""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import text as sql_text

from src.app.core.workflows import service as workflows_service
from src.app.core.workflows.exceptions import WorkflowVersionConflict
from src.app.core.workflows.router import _workflow_http_map
from src.app.core.workflows.schemas import WorkflowGraph, WorkflowUpdate
from src.app.shared.context import RequestContext, reset_context, set_context
from tests.workflows.test_version_history import _make_workflow, _swapped_graph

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


@pytest_asyncio.fixture
async def saved_twice(test_db, org_id):
    """A workflow someone saved after it was opened at version 1."""
    token = set_context(RequestContext(org_id=org_id))
    try:
        workflow = await _make_workflow(test_db, org_id=org_id)
        workflow_id = workflow.id
        await workflows_service.update_workflow(
            test_db,
            org_id=org_id,
            user_id=None,
            workflow_id=workflow_id,
            payload=WorkflowUpdate(
                graph=WorkflowGraph.model_validate(_swapped_graph()), expected_version=1
            ),
        )
        yield workflow_id
    finally:
        reset_context(token)


def test_every_change_but_a_folder_move_needs_the_version():
    with pytest.raises(ValidationError, match="expected_version is required"):
        WorkflowUpdate(name="Renamed")

    WorkflowUpdate(folder_id=uuid.uuid4())
    WorkflowUpdate(folder_id=None)
    WorkflowUpdate(name="Renamed", expected_version=3)


async def test_saving_over_a_newer_version_is_refused(test_db, org_id, saved_twice):
    with pytest.raises(WorkflowVersionConflict) as exc:
        await workflows_service.update_workflow(
            test_db,
            org_id=org_id,
            user_id=None,
            workflow_id=saved_twice,
            payload=WorkflowUpdate(name="My edit", expected_version=1),
        )
    assert exc.value.current_version == 2


async def test_saving_on_the_latest_version_goes_through(test_db, org_id, saved_twice):
    updated = await workflows_service.update_workflow(
        test_db,
        org_id=org_id,
        user_id=None,
        workflow_id=saved_twice,
        payload=WorkflowUpdate(
            graph=WorkflowGraph.model_validate(_swapped_graph()), expected_version=2
        ),
    )
    assert updated.current_version == 3


async def test_activating_an_older_version_is_refused(test_db, org_id, saved_twice):
    with pytest.raises(WorkflowVersionConflict):
        await workflows_service.change_status(
            test_db,
            org_id=org_id,
            user_id=None,
            workflow_id=saved_twice,
            new_status="active",
            expected_version=1,
        )


async def test_rolling_back_over_a_newer_version_is_refused(test_db, org_id, saved_twice):
    with pytest.raises(WorkflowVersionConflict):
        await workflows_service.rollback_workflow(
            test_db,
            org_id=org_id,
            user_id=None,
            workflow_id=saved_twice,
            target_version=1,
            expected_version=1,
        )


def test_conflict_is_a_409_with_the_saved_version():
    exc = _workflow_http_map(WorkflowVersionConflict(7))

    assert exc.status_code == 409
    assert exc.detail["code"] == "version_conflict"
    assert exc.detail["current_version"] == 7
