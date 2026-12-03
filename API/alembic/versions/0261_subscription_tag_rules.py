"""Form tag rules on ad-platform lead-form subscriptions.

lead-tag-nurture Step 7. ``tag_rules`` holds the tags a Meta / Google
lead form gives each lead's person (``leads.schemas.TagRules``): fixed
tags plus tags from answers. ``{}`` = no rules, so existing forms are
unchanged.

Revision ID: 0261_subscription_tag_rules
Revises: 0260_message_failed_status
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0261_subscription_tag_rules"
down_revision: str | None = "0260_message_failed_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tbl_integration_subscriptions",
        sa.Column(
            "tag_rules",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("tbl_integration_subscriptions", "tag_rules")
