"""template_seed_key — find a seeded template by a fixed key, never by name.

workflow-sequences Step 11. ``tbl_message_templates.seed_key`` (nullable)
marks templates the platform seeded for a sequence (``seq.welcome.day1``, …);
unique per org. Sequences reference their templates through it, so a
same-named template someone else created is never picked up.

Downgrade drops the index and column.

Revision ID: 0256_template_seed_key
Revises: 0255_workflow_run_contact_index
Create Date: 2026-12-01 22:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0256_template_seed_key"
down_revision: str | None = "0255_workflow_run_contact_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tbl_message_templates", sa.Column("seed_key", sa.String(64), nullable=True))
    op.create_index(
        "uq_message_templates_org_seed_key",
        "tbl_message_templates",
        ["org_id", "seed_key"],
        unique=True,
        postgresql_where=sa.text("seed_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_message_templates_org_seed_key", table_name="tbl_message_templates")
    op.drop_column("tbl_message_templates", "seed_key")
