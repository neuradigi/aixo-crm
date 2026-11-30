"""wa_template_meta_components — keep Meta's own copy of each WhatsApp template.

update-status-refresh Step 1. Adds nullable ``tbl_whatsapp_templates.meta_components``
(JSONB): Meta's raw ``components`` as of the last template sync. The follow-up
auto-send reads it to tell whether every parameter Meta expects can be filled
(buttons, media headers and slot counts are not visible from the other columns).
NULL (every existing row) until the next sync; the check then falls back to the
authored ``body_components`` and the header columns.

Downgrade drops the column; the next sync after a re-upgrade repopulates it.

Revision ID: 0248_wa_template_meta_components
Revises: 0247_auto_send_send_at
Create Date: 2026-11-30 14:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0248_wa_template_meta_components"
down_revision: str | None = "0247_auto_send_send_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tbl_whatsapp_templates",
        sa.Column("meta_components", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tbl_whatsapp_templates", "meta_components")
