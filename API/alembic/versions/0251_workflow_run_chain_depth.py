"""workflow_run_chain_depth — loop guard for workflows starting workflows.

workflow-builder-contract Step 5 (D6). Adds ``tbl_workflow_runs.chain_depth``:
how many workflow hops led to the run (0 = started by a person, a schedule or
an outside event). The engine sets it; a run deeper than the limit is recorded
as stopped. Existing runs get 0.

Downgrade drops the column.

Revision ID: 0251_workflow_run_chain_depth
Revises: 0250_custom_field_retired_keys
Create Date: 2026-12-01 13:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0251_workflow_run_chain_depth"
down_revision: str | None = "0250_custom_field_retired_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tbl_workflow_runs",
        sa.Column("chain_depth", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )


def downgrade() -> None:
    op.drop_column("tbl_workflow_runs", "chain_depth")
