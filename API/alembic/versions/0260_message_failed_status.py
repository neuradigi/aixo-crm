"""Record WhatsApp delivery failures on inbox messages.

lead-tag-nurture Step 6. Meta's ``failed`` status was only mirrored onto
campaign rows; an inbox / workflow template send that Meta later failed
looked delivered-pending forever. ``failed_at`` + ``failure_reason`` hold
it on ``tbl_messages``. Both nullable — no backfill.

Revision ID: 0260_message_failed_status
Revises: 0259_bf_workflows_webhooks_perm
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0260_message_failed_status"
down_revision: str | None = "0259_bf_workflows_webhooks_perm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tbl_messages", sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("tbl_messages", sa.Column("failure_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("tbl_messages", "failure_reason")
    op.drop_column("tbl_messages", "failed_at")
