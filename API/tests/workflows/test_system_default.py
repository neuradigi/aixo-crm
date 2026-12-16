"""Seeded workflows install as drafts (``tasks/workflow-safety`` step 3).

Covers:

  * Every gallery seed — including New Lead Auto-Triage, Deal Won
    Alert and Daily Digest, which used to install active and
    archive-locked — installs as ``draft`` with
    ``is_system_default=False``, both via the seeder and when a new
    org is provisioned.
  * Those three can now be archived like any other workflow.
  * Rows installed as system defaults before the change still refuse
    archive (:class:`WorkflowLocked`).
  * The Lead Auto-Triage seed graph has the expected structure (6
    nodes: lead.created trigger, source switch with the paid-ad tag,
    tag, task, goal). No routing or notify step: the lead intake
    assigns owners and the core bells them.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy import text as sql_text

from src.app.core.tenants.service import create_organization
from src.app.core.workflows import service as workflows_service
from src.app.core.workflows import templates_gallery as wf_gallery
from src.app.core.workflows.exceptions import WorkflowLocked
from src.app.core.workflows.models import Workflow, WorkflowStatus
from src.app.core.workflows.seeds import install_seeded_workflows
from src.app.shared.context import RequestContext, reset_context, set_context

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Catalog invariants
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Lead Auto-Triage graph structure
# ---------------------------------------------------------------------------


def test_lead_auto_triage_graph_has_expected_structure():
    """Pin the 6-node intake graph so a refactor of
    `_lead_auto_triage_graph` can't silently drop required steps."""
    entry = next(e for e in wf_gallery.CATALOG if e.id == "lead.auto_triage")
    graph = entry.graph_preview
    nodes_by_type: dict[str, int] = {}
    for node in graph["nodes"]:
        nodes_by_type[node["type"]] = nodes_by_type.get(node["type"], 0) + 1

    # Trigger.
    assert nodes_by_type.get("trigger") == 1
    # One branch.switch on the lead's source (there's no score on
    # lead.created to switch on).
    assert nodes_by_type.get("branch.switch") == 1
    # No routing or notify step: the lead intake round-robins inbound
    # leads (a hand-added lead stays with its creator) and the core
    # bells the new owner, so re-routing here would override both.
    assert not any(t.startswith("routing.") for t in nodes_by_type)
    assert "flow_control.notify_user" not in nodes_by_type
    # No stamp steps: they wrote fields a workflow can't set
    # (workflow-builder-contract step 12).
    assert "record.update_lead_field" not in nodes_by_type
    assert "record.update_contact_field" not in nodes_by_type
    # Paid-ad tag + auto-triaged tag, task for the lead owner.
    assert nodes_by_type.get("tagging.add_tag") == 2
    assert nodes_by_type.get("record.create_task") == 1
    task = next(n for n in graph["nodes"] if n["type"] == "record.create_task")
    assert task["config"]["assignee"] == {"kind": "lead_owner"}
    # No Slack step (it can't run without an org Slack connection);
    # one Goal step (workflow-builder-contract step 6b).
    assert "send.slack" not in nodes_by_type
    assert nodes_by_type.get("flow_control.goal") == 1

    # Trigger fires on lead.created.
    trigger = next(n for n in graph["nodes"] if n["type"] == "trigger")
    assert trigger["config"]["event_type"] == "lead.created"


# ---------------------------------------------------------------------------
# Seeder behaviour
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def org_id(test_db):
    org_id = uuid.uuid4()
    await test_db.execute(
        sql_text("INSERT INTO tbl_organizations (id, name, slug) VALUES (:id, :name, :slug)"),
        {
            "id": str(org_id),
            "name": "SysDefDemo",
            "slug": f"sysdef-{org_id.hex[:6]}",
        },
    )
    await test_db.commit()
    return org_id


async def _list_workflows(test_db, org_id):
    return list(
        (await test_db.execute(select(Workflow).where(Workflow.org_id == org_id))).scalars()
    )


_FORMER_SYSTEM_DEFAULTS = {
    "New Lead Auto-Triage",
    "Deal Won Alert",
    "Daily Digest to Sales Manager",
}


async def test_every_seed_installs_as_an_unprotected_draft(test_db, org_id):
    token = set_context(RequestContext(org_id=org_id))
    try:
        await install_seeded_workflows(test_db, org_id=org_id)
        await test_db.commit()
        rows = await _list_workflows(test_db, org_id)
    finally:
        reset_context(token)

    assert _FORMER_SYSTEM_DEFAULTS <= {w.name for w in rows}
    for wf in rows:
        assert wf.status == WorkflowStatus.draft, f"{wf.name} installed {wf.status.value}"
        assert wf.is_system_default is False, f"{wf.name} installed archive-locked"


# ---------------------------------------------------------------------------
# Service guards
# ---------------------------------------------------------------------------


async def test_archive_refuses_on_system_default(test_db, org_id):
    """A row installed as a system default by the older seeder still
    raises :class:`WorkflowLocked` on archive."""
    token = set_context(RequestContext(org_id=org_id))
    try:
        await install_seeded_workflows(test_db, org_id=org_id)
        await test_db.commit()
        rows = await _list_workflows(test_db, org_id)
        sys_default = next(w for w in rows if w.name == "New Lead Auto-Triage")
        sys_default.is_system_default = True
        await test_db.commit()

        with pytest.raises(WorkflowLocked):
            await workflows_service.archive_workflow(
                test_db,
                org_id=org_id,
                user_id=None,
                workflow_id=sys_default.id,
            )
    finally:
        reset_context(token)


async def test_former_system_default_can_be_archived(test_db, org_id):
    """Auto-Triage installed by the current seeder archives normally."""
    token = set_context(RequestContext(org_id=org_id))
    try:
        await install_seeded_workflows(test_db, org_id=org_id)
        await test_db.commit()
        rows = await _list_workflows(test_db, org_id)
        regular = next(w for w in rows if w.name == "New Lead Auto-Triage")

        result = await workflows_service.archive_workflow(
            test_db,
            org_id=org_id,
            user_id=None,
            workflow_id=regular.id,
        )
        assert result.status == WorkflowStatus.archived
    finally:
        reset_context(token)


# ---------------------------------------------------------------------------
# Org provisioning hook
# ---------------------------------------------------------------------------


async def test_create_organization_provisions_workflows_as_drafts(test_db):
    """A brand new org gets the three former system defaults as
    ordinary drafts — none of them starts running on its own."""
    org = await create_organization(test_db, name="DayOneCRM")
    await test_db.commit()
    rows = await _list_workflows(test_db, org.id)
    former = [w for w in rows if w.name in _FORMER_SYSTEM_DEFAULTS]
    assert {w.name for w in former} == _FORMER_SYSTEM_DEFAULTS
    assert all(w.status == WorkflowStatus.draft for w in former)
    assert not any(w.is_system_default for w in rows)
