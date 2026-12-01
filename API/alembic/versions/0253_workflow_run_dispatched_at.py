"""workflow_run_dispatched_at — dispatch lease for the resume sweep.

workflow-sequences Step 2. ``tbl_workflow_runs.dispatched_at`` records when a
run was last put on the queue for its current due time; the 60 s sweep skips
runs dispatched in the last few minutes, so a run already queued isn't queued
again on every tick.

Downgrade drops the column.

Revision ID: 0253_workflow_run_dispatched_at
Revises: 0252_workflow_run_due_time
Create Date: 2026-12-01 19:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0253_workflow_run_dispatched_at"
down_revision: str | None = "0252_workflow_run_due_time"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tbl_workflow_runs",
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tbl_workflow_runs", "dispatched_at")
