"""workflow_run_contact_index — find a contact's runs, active or finished.

workflow-sequences Steps 8-9. "Same email, same day" looks at a contact's
recent sends across all their runs (finished ones too), so the active-only
``ix_workflow_runs_active_contact`` (0254) becomes a full
``(org_id, contact_id)`` index, which also serves stop rules.

Downgrade restores the partial index.

Revision ID: 0255_workflow_run_contact_index
Revises: 0254_workflow_stop_rules
Create Date: 2026-12-01 21:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0255_workflow_run_contact_index"
down_revision: str | None = "0254_workflow_stop_rules"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("ix_workflow_runs_active_contact", table_name="tbl_workflow_runs")
    op.create_index("ix_workflow_runs_org_contact", "tbl_workflow_runs", ["org_id", "contact_id"])


def downgrade() -> None:
    op.drop_index("ix_workflow_runs_org_contact", table_name="tbl_workflow_runs")
    op.create_index(
        "ix_workflow_runs_active_contact",
        "tbl_workflow_runs",
        ["org_id", "contact_id"],
        postgresql_where=sa.text("status IN ('pending', 'running', 'paused')"),
    )
