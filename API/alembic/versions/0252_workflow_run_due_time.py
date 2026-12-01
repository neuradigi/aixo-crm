"""workflow_run_due_time — every pending run says when it is due; claims are stamped.

workflow-sequences Step 1. A run waiting days on a Wait step used to be killed
by the orphan reaper (any ``pending`` run older than 1 hour). The engine now
keeps ``next_step_at`` set on every pending run and claims a step with a
compare-and-set that stamps ``claimed_at``; the reaper looks only at runs stuck
in ``running``.

- ``tbl_workflow_runs.claimed_at`` (nullable).
- Pending rows without a due time get ``now()``.
- CHECK: a pending run always has ``next_step_at``.
- Partial index on ``claimed_at`` for running runs (interrupted-run reaper).
- Index on ``tbl_workflow_event_waits.run_id`` (the sweep skips runs that hold
  an event wait).

Downgrade drops the index, constraint and column; backfilled due times stay
(harmless: the old engine treats them as already due).

Revision ID: 0252_workflow_run_due_time
Revises: 0251_workflow_run_chain_depth
Create Date: 2026-12-01 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0252_workflow_run_due_time"
down_revision: str | None = "0251_workflow_run_chain_depth"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tbl_workflow_runs",
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE tbl_workflow_runs SET next_step_at = now() "
        "WHERE status = 'pending' AND next_step_at IS NULL"
    )
    op.create_check_constraint(
        "ck_workflow_runs_pending_has_due_time",
        "tbl_workflow_runs",
        "status <> 'pending' OR next_step_at IS NOT NULL",
    )
    op.create_index(
        "ix_workflow_runs_running_claimed",
        "tbl_workflow_runs",
        ["claimed_at"],
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "ix_workflow_event_waits_run",
        "tbl_workflow_event_waits",
        ["run_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_workflow_event_waits_run", table_name="tbl_workflow_event_waits")
    op.drop_index("ix_workflow_runs_running_claimed", table_name="tbl_workflow_runs")
    op.drop_constraint("ck_workflow_runs_pending_has_due_time", "tbl_workflow_runs", type_="check")
    op.drop_column("tbl_workflow_runs", "claimed_at")
