"""workflow_stop_rules — "stop when" rules, the record a run is about, why it ended.

workflow-sequences Step 7.

- ``tbl_workflows.stop_rules`` JSONB array of rule keys (default ``[]``).
- ``tbl_workflow_runs.entity_type`` / ``entity_id`` — the lead or invoice a
  run started by a ``lead.*`` / ``invoice.*`` event is about.
- ``tbl_workflow_runs.end_reason`` — fixed code for a run that didn't finish
  naturally (``stop:lead_lost``, ``archived``, …).
- Partial indexes on active runs (pending / running / paused) by entity and
  by contact, for stopping runs when an event arrives.
- Backfill: active runs started by a core lead / invoice event get their
  entity when the payload's id is a UUID of a record in the run's org
  (never a bare cast; ``custom.*`` events are skipped).

Downgrade drops the indexes and columns.

Revision ID: 0254_workflow_stop_rules
Revises: 0253_workflow_run_dispatched_at
Create Date: 2026-12-01 20:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from alembic import op

revision: str = "0254_workflow_stop_rules"
down_revision: str | None = "0253_workflow_run_dispatched_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE = "status IN ('pending', 'running', 'paused')"
_UUID_RE = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


def _backfill(entity: str, key: str, prefix: str, table: str) -> None:
    """The run's payload doesn't keep the event type, so the workflow's
    trigger (``enabled_event_types``) decides whether it is a core
    ``prefix`` event."""
    op.execute(
        f"""
        UPDATE tbl_workflow_runs r
           SET entity_type = '{entity}',
               entity_id = (r.trigger_payload->>'{key}')::uuid
          FROM tbl_workflows w
         WHERE w.id = r.workflow_id
           AND r.status IN ('pending', 'running', 'paused')
           AND r.entity_id IS NULL
           AND EXISTS (
                 SELECT 1 FROM unnest(w.enabled_event_types) AS et
                  WHERE et LIKE '{prefix}%'
               )
           AND EXISTS (
                 SELECT 1 FROM {table} t
                  WHERE t.org_id = r.org_id
                    AND t.id = CASE
                          WHEN r.trigger_payload->>'{key}' ~ '{_UUID_RE}'
                          THEN (r.trigger_payload->>'{key}')::uuid
                        END
               )
        """
    )


def upgrade() -> None:
    op.add_column(
        "tbl_workflows",
        sa.Column("stop_rules", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.create_check_constraint(
        "ck_workflows_stop_rules_array",
        "tbl_workflows",
        "jsonb_typeof(stop_rules) = 'array'",
    )
    op.add_column("tbl_workflow_runs", sa.Column("entity_type", sa.Text(), nullable=True))
    op.add_column("tbl_workflow_runs", sa.Column("entity_id", UUID(as_uuid=True), nullable=True))
    op.add_column("tbl_workflow_runs", sa.Column("end_reason", sa.Text(), nullable=True))
    op.create_index(
        "ix_workflow_runs_active_entity",
        "tbl_workflow_runs",
        ["org_id", "entity_type", "entity_id"],
        postgresql_where=sa.text(_ACTIVE),
    )
    op.create_index(
        "ix_workflow_runs_active_contact",
        "tbl_workflow_runs",
        ["org_id", "contact_id"],
        postgresql_where=sa.text(_ACTIVE),
    )
    _backfill("lead", "lead_id", "lead.", "tbl_leads")
    _backfill("invoice", "invoice_id", "invoice.", "tbl_invoices")


def downgrade() -> None:
    op.drop_index("ix_workflow_runs_active_contact", table_name="tbl_workflow_runs")
    op.drop_index("ix_workflow_runs_active_entity", table_name="tbl_workflow_runs")
    op.drop_column("tbl_workflow_runs", "end_reason")
    op.drop_column("tbl_workflow_runs", "entity_id")
    op.drop_column("tbl_workflow_runs", "entity_type")
    op.drop_constraint("ck_workflows_stop_rules_array", "tbl_workflows", type_="check")
    op.drop_column("tbl_workflows", "stop_rules")
