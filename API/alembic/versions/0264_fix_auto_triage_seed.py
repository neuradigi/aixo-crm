"""fix_auto_triage_seed — make existing orgs' New Lead Auto-Triage runnable.

Orgs created before ``tasks/workflow-safety`` hold an ACTIVE copy of
New Lead Auto-Triage whose round-robin step looks for a role named
"Sales" (no org has one) and whose task step reads a routing output
that is never produced, so every run skipped all its real steps. Orgs
created after it hold a draft whose round-robin step has no pool and
can't go live. The seed graph is now tag + follow-up task only: the
lead intake round-robins inbound leads across everyone with
``leads.own``, a hand-added lead stays with its creator, and the core
notifies the new owner — so a routing step here would override both.

A copy is upgraded when its seeded round-robin step
(``lead-triage-route``) still has no pool and the copy is either
untouched (``current_version = 1``) or still names the "Sales" role.
It gets the new graph, goal, trigger list and description, and a new
version row; its status is unchanged, so active copies start working.
A copy someone pointed at a real pool is left alone. When the version
being replaced has no ``tbl_workflow_versions`` row (older seeders
didn't always write one) it is recorded first, so downgrade can put it
back.

The graph is frozen here rather than imported from the gallery, so a
later gallery edit can't change what this migration writes.

Downgrade restores each upgraded copy's previous graph, goal, trigger
list and version number and drops the upgrade's version row. The
description keeps the new wording (cosmetic; the old text varied by
seed date).

Revision ID: 0264_fix_auto_triage_seed
Revises: 0263_bf_leads_own_admin_emp
Create Date: 2026-12-16 10:00:00.000000

"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "0264_fix_auto_triage_seed"
down_revision: str | None = "0263_bf_leads_own_admin_emp"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.workflows.fix_auto_triage_seed")

_NAME = "New Lead Auto-Triage"
_ROUTE_ID = "lead-triage-route"
_GOAL_ID = "lead-triage-goal"
_CHANGE_NOTE = "Auto-Triage fix: tag + follow-up task; the lead intake assigns owners"
_RECORDED_NOTE = "Version recorded before the Auto-Triage fix"
_DESCRIPTION = (
    "Tag every new lead (paid-ad leads too) and create a follow-up task for its owner, "
    "due tomorrow."
)

_GRAPH: dict[str, Any] = {
    "nodes": [
        {
            "id": "lead-triage-trigger",
            "type": "trigger",
            "position": {"x": 360, "y": 40},
            "config": {"event_type": "lead.created", "conditions": None},
            "label": "New lead created",
        },
        {
            "id": "lead-triage-source-branch",
            "type": "branch.switch",
            "position": {"x": 360, "y": 180},
            "config": {
                "path": "source",
                "branches": [
                    {"label": "google_ads", "value": "google_ads"},
                    {"label": "meta_ads", "value": "meta_ads"},
                ],
            },
            "label": "By source",
        },
        {
            "id": "lead-triage-paid-tag",
            "type": "tagging.add_tag",
            "position": {"x": 640, "y": 320},
            "config": {"tag": "paid-ad"},
            "label": "Tag paid ad",
        },
        {
            "id": "lead-triage-tag",
            "type": "tagging.add_tag",
            "position": {"x": 360, "y": 460},
            "config": {"tag": "auto-triaged"},
            "label": "Tag auto-triaged",
        },
        {
            "id": "lead-triage-task",
            "type": "record.create_task",
            "position": {"x": 360, "y": 600},
            "config": {
                "title": "Follow up with {{lead.full_name}}",
                "description": (
                    "Lead from {{lead.source}}. Contact: {{contact.email}} / {{contact.phone}}"
                ),
                "assignee": {"kind": "lead_owner"},
                "related_to": "lead",
                "due_in_days": 1,
                "priority": "med",
            },
            "label": "Follow-up task",
        },
        {
            "id": _GOAL_ID,
            "type": "flow_control.goal",
            "position": {"x": 360, "y": 740},
            "config": {"name": "Lead triaged"},
            "label": "Lead triaged",
        },
    ],
    "edges": [
        {
            "id": "e-1",
            "source": "lead-triage-trigger",
            "target": "lead-triage-source-branch",
            "label": None,
        },
        {
            "id": "e-2a",
            "source": "lead-triage-source-branch",
            "target": "lead-triage-paid-tag",
            "label": "google_ads",
        },
        {
            "id": "e-2b",
            "source": "lead-triage-source-branch",
            "target": "lead-triage-paid-tag",
            "label": "meta_ads",
        },
        {
            "id": "e-2c",
            "source": "lead-triage-source-branch",
            "target": "lead-triage-tag",
            "label": "default",
        },
        {"id": "e-3", "source": "lead-triage-paid-tag", "target": "lead-triage-tag", "label": None},
        {"id": "e-4", "source": "lead-triage-tag", "target": "lead-triage-task", "label": None},
        {"id": "e-5", "source": "lead-triage-task", "target": _GOAL_ID, "label": None},
    ],
}


def _nodes(graph: Any) -> list[dict[str, Any]]:
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    return [n for n in nodes if isinstance(n, dict)] if isinstance(nodes, list) else []


def _goal_node_id(graph: Any) -> str | None:
    goals = [n.get("id") for n in _nodes(graph) if n.get("type") == "flow_control.goal"]
    return goals[0] if len(goals) == 1 else None


def _event_types(graph: Any) -> list[str]:
    out: list[str] = []
    for node in _nodes(graph):
        if str(node.get("type") or "").startswith("trigger"):
            event_type = (node.get("config") or {}).get("event_type")
            if isinstance(event_type, str) and event_type:
                out.append(event_type)
    return out


def upgrade() -> None:
    bind = op.get_bind()
    meta = sa.MetaData()
    workflows = sa.Table("tbl_workflows", meta, autoload_with=bind)
    versions = sa.Table("tbl_workflow_versions", meta, autoload_with=bind)

    rows = bind.execute(
        sa.text(
            """
            SELECT w.id, w.org_id, w.current_version, w.graph
              FROM tbl_workflows w
             WHERE w.name = :name
               AND EXISTS (
                   SELECT 1
                     FROM jsonb_array_elements(
                            CASE WHEN jsonb_typeof(w.graph -> 'nodes') = 'array'
                                 THEN w.graph -> 'nodes' ELSE '[]'::jsonb END
                          ) n
                    WHERE n ->> 'id' = :route_id
                      AND n ->> 'type' = 'routing.round_robin'
                      AND NOT (COALESCE(n -> 'config', '{}'::jsonb) ? 'pool')
                      AND (w.current_version = 1 OR n -> 'config' ->> 'role' = 'Sales')
               )
            """
        ),
        {"name": _NAME, "route_id": _ROUTE_ID},
    ).all()

    recorded = {
        (r.workflow_id, r.version)
        for r in bind.execute(
            sa.select(versions.c.workflow_id, versions.c.version).where(
                versions.c.workflow_id.in_([row.id for row in rows])
            )
        ).all()
    }

    for row in rows:
        if (row.id, row.current_version) not in recorded:
            bind.execute(
                versions.insert().values(
                    id=uuid.uuid4(),
                    org_id=row.org_id,
                    workflow_id=row.id,
                    version=row.current_version,
                    graph=row.graph,
                    change_note=_RECORDED_NOTE,
                )
            )
        new_version = row.current_version + 1
        bind.execute(
            workflows.update()
            .where(workflows.c.id == row.id)
            .values(
                graph=_GRAPH,
                goal_node_id=_GOAL_ID,
                enabled_event_types=_event_types(_GRAPH),
                description=_DESCRIPTION,
                current_version=new_version,
                updated_at=sa.func.now(),
            )
        )
        bind.execute(
            versions.insert().values(
                id=uuid.uuid4(),
                org_id=row.org_id,
                workflow_id=row.id,
                version=new_version,
                graph=_GRAPH,
                change_note=_CHANGE_NOTE,
            )
        )
    logger.info("fix_auto_triage_seed upgraded=%d", len(rows))


def downgrade() -> None:
    bind = op.get_bind()
    meta = sa.MetaData()
    workflows = sa.Table("tbl_workflows", meta, autoload_with=bind)
    versions = sa.Table("tbl_workflow_versions", meta, autoload_with=bind)

    rows = bind.execute(
        sa.select(workflows.c.id, workflows.c.current_version, versions.c.id.label("version_id"))
        .select_from(
            workflows.join(
                versions,
                sa.and_(
                    versions.c.workflow_id == workflows.c.id,
                    versions.c.version == workflows.c.current_version,
                ),
            )
        )
        .where(versions.c.change_note == _CHANGE_NOTE)
    ).all()

    wanted = {(row.id, row.current_version - 1) for row in rows}
    previous = {
        r.workflow_id: r.graph
        for r in bind.execute(
            sa.select(versions.c.workflow_id, versions.c.version, versions.c.graph).where(
                versions.c.workflow_id.in_([row.id for row in rows])
            )
        ).all()
        if (r.workflow_id, r.version) in wanted
    }

    restored = 0
    for row in rows:
        graph = previous.get(row.id)
        if graph is None:
            continue
        bind.execute(
            workflows.update()
            .where(workflows.c.id == row.id)
            .values(
                graph=graph,
                goal_node_id=_goal_node_id(graph),
                enabled_event_types=_event_types(graph),
                current_version=row.current_version - 1,
                updated_at=sa.func.now(),
            )
        )
        bind.execute(versions.delete().where(versions.c.id == row.version_id))
        restored += 1
    logger.info("fix_auto_triage_seed restored=%d", restored)
