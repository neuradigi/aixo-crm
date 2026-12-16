"""fix_stale_system_seeds — the two day-one seeds that are live but can't run.

Orgs created before ``tasks/workflow-safety`` hold two ACTIVE system
defaults that start on every matching event and then skip their only
real step:

* "Deal Won Alert (Slack)" — its Send Slack step has no configuration
  and Slack isn't built (``slack_webhook_missing``). An untouched copy
  (``current_version = 1``, still holding the ``send.slack`` step) gets
  the gallery's in-app version: tell the lead owner in the CRM. It is
  renamed "Deal Won Alert" unless the org already has a workflow by
  that name, gets a new version row, and stays active — so it starts
  working.
* "Daily Digest to Sales Manager" — its Send email step has no
  recipient or template (``recipient_kind_missing``) and it fires on
  every lead update; there is no digest feature behind it. An untouched
  copy (``current_version = 1``) is archived and loses the system-default
  flag that blocked archiving. Its graph has no wait step, so no run can
  be in progress; run history stays.

A copy someone edited (a later version) is left alone. When the version
being replaced has no ``tbl_workflow_versions`` row it is recorded
first, so downgrade can put it back. The graph is frozen here rather
than imported from the gallery, so a later gallery edit can't change
what this migration writes.

Downgrade restores each swapped Deal Won copy's previous graph, goal,
trigger list, version, name and description and drops the upgrade's
version row; archived Daily Digest copies go back to active system
defaults.

Revision ID: 0268_fix_stale_system_seeds
Revises: 0267_preset_wa_tpl_for_meta
Create Date: 2026-12-16 18:00:00.000000

"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "0268_fix_stale_system_seeds"
down_revision: str | None = "0267_preset_wa_tpl_for_meta"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.workflows.fix_stale_system_seeds")

_SLACK_NAME = "Deal Won Alert (Slack)"
_SLACK_DESCRIPTION = (
    "Internal Slack ping to #sales-wins when a lead converts. "
    "Day-one system default — install active."
)
_DEAL_WON_NAME = "Deal Won Alert"
_DEAL_WON_DESCRIPTION = "Notifies the lead owner in the CRM when their lead moves to Won."
_GOAL_ID = "deal-won-goal"
_CHANGE_NOTE = "Deal Won fix: in-app alert to the lead owner instead of Slack"
_RECORDED_NOTE = "Version recorded before the Deal Won fix"

_DIGEST_NAME = "Daily Digest to Sales Manager"

_GRAPH: dict[str, Any] = {
    "nodes": [
        {
            "id": "deal-won-trigger",
            "type": "trigger",
            "position": {"x": 240, "y": 80},
            "config": {"event_type": "lead.converted", "conditions": None},
            "label": "Lead won",
        },
        {
            "id": "deal-won-notify",
            "type": "flow_control.notify_user",
            "position": {"x": 240, "y": 220},
            "config": {
                "recipient": {"kind": "lead_owner"},
                "title": "Deal won 🎉",
                "body": "{{lead.full_name}} just moved to Won.",
            },
            "label": "Tell the lead owner",
        },
        {
            "id": _GOAL_ID,
            "type": "flow_control.goal",
            "position": {"x": 240, "y": 360},
            "config": {"name": "Alert sent"},
            "label": "Alert sent",
        },
    ],
    "edges": [
        {"id": "e-1", "source": "deal-won-trigger", "target": "deal-won-notify", "label": None},
        {"id": "e-2", "source": "deal-won-notify", "target": _GOAL_ID, "label": None},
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


def _upgrade_deal_won(bind: Any, workflows: sa.Table, versions: sa.Table) -> int:
    rows = bind.execute(
        sa.text(
            """
            SELECT w.id, w.org_id, w.current_version, w.graph
              FROM tbl_workflows w
             WHERE w.name = :name
               AND w.current_version = 1
               AND EXISTS (
                   SELECT 1
                     FROM jsonb_array_elements(
                            CASE WHEN jsonb_typeof(w.graph -> 'nodes') = 'array'
                                 THEN w.graph -> 'nodes' ELSE '[]'::jsonb END
                          ) n
                    WHERE n ->> 'type' = 'send.slack'
               )
            """
        ),
        {"name": _SLACK_NAME},
    ).all()
    if not rows:
        return 0

    ids = [row.id for row in rows]
    recorded = {
        (r.workflow_id, r.version)
        for r in bind.execute(
            sa.select(versions.c.workflow_id, versions.c.version).where(
                versions.c.workflow_id.in_(ids)
            )
        ).all()
    }
    # Orgs that already have a "Deal Won Alert" (e.g. from the gallery)
    # keep the old name on this copy rather than show two of the same.
    name_taken = {
        r.org_id
        for r in bind.execute(
            sa.select(workflows.c.org_id).where(workflows.c.name == _DEAL_WON_NAME)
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
                name=_SLACK_NAME if row.org_id in name_taken else _DEAL_WON_NAME,
                graph=_GRAPH,
                goal_node_id=_GOAL_ID,
                enabled_event_types=_event_types(_GRAPH),
                description=_DEAL_WON_DESCRIPTION,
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
    return len(rows)


def upgrade() -> None:
    bind = op.get_bind()
    meta = sa.MetaData()
    workflows = sa.Table("tbl_workflows", meta, autoload_with=bind)
    versions = sa.Table("tbl_workflow_versions", meta, autoload_with=bind)

    swapped = _upgrade_deal_won(bind, workflows, versions)
    archived = bind.execute(
        workflows.update()
        .where(
            workflows.c.name == _DIGEST_NAME,
            workflows.c.current_version == 1,
            workflows.c.is_system_default.is_(True),
            workflows.c.status != "archived",
        )
        .values(status="archived", is_system_default=False, updated_at=sa.func.now())
    ).rowcount
    logger.info("fix_stale_system_seeds deal_won_swapped=%d digest_archived=%d", swapped, archived)


def downgrade() -> None:
    bind = op.get_bind()
    meta = sa.MetaData()
    workflows = sa.Table("tbl_workflows", meta, autoload_with=bind)
    versions = sa.Table("tbl_workflow_versions", meta, autoload_with=bind)

    bind.execute(
        workflows.update()
        .where(
            workflows.c.name == _DIGEST_NAME,
            workflows.c.current_version == 1,
            workflows.c.is_system_default.is_(False),
            workflows.c.status == "archived",
        )
        .values(status="active", is_system_default=True, updated_at=sa.func.now())
    )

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
                name=_SLACK_NAME,
                description=_SLACK_DESCRIPTION,
                graph=graph,
                goal_node_id=_goal_node_id(graph),
                enabled_event_types=_event_types(graph),
                current_version=row.current_version - 1,
                updated_at=sa.func.now(),
            )
        )
        bind.execute(versions.delete().where(versions.c.id == row.version_id))
        restored += 1
    logger.info("fix_stale_system_seeds restored=%d", restored)
