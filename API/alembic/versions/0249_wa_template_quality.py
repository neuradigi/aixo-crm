"""wa_template_quality — Meta's quality rating per WhatsApp template.

templates-page-refresh Step 3. Adds two nullable columns to
``tbl_whatsapp_templates``:

* ``quality_score`` (varchar 16) — Meta's ``quality_score.score``: ``GREEN``
  (high) · ``YELLOW`` (medium) · ``RED`` (low) · ``UNKNOWN`` (not rated yet).
  Drives the Health column on the templates page.
* ``quality_updated_at`` (timestamptz) — when Meta measured that score
  (``quality_score.date`` / the webhook's ``entry.time``); a score older
  than the stored one is ignored.

NULL on every existing row until the next sync or quality webhook. Both are
cleared whenever the template is submitted to Meta again, so an old score
never sits on a new submission.

Downgrade drops both columns; the next sync after a re-upgrade repopulates.

Revision ID: 0249_wa_template_quality
Revises: 0248_wa_template_meta_components
Create Date: 2026-11-30 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0249_wa_template_quality"
down_revision: str | None = "0248_wa_template_meta_components"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tbl_whatsapp_templates",
        sa.Column("quality_score", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "tbl_whatsapp_templates",
        sa.Column("quality_updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tbl_whatsapp_templates", "quality_updated_at")
    op.drop_column("tbl_whatsapp_templates", "quality_score")
