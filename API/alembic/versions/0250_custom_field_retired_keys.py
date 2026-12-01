"""custom_field_retired_keys — keys of deleted custom fields stay taken.

auto-keys Step 2. Creates ``tbl_custom_field_retired_keys``: one row per
``(org_id, entity_type, field_key)`` whose definition was deleted. Custom
field keys are derived from labels, so without this a new field with a
deleted field's label would take the same key and re-bind the old values,
template tokens and date-scheduled events that still point at it.

Fields deleted before this migration are not recorded.

Downgrade drops the table.

Revision ID: 0250_custom_field_retired_keys
Revises: 0249_wa_template_quality
Create Date: 2026-12-01 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from src.app.shared.rls import apply_rls, drop_rls

revision: str = "0250_custom_field_retired_keys"
down_revision: str | None = "0249_wa_template_quality"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "tbl_custom_field_retired_keys"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tbl_organizations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("entity_type", sa.String(64), nullable=False),
        sa.Column("field_key", sa.String(64), nullable=False),
        sa.Column(
            "retired_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "org_id",
            "entity_type",
            "field_key",
            name="uq_custom_field_retired_keys_org_entity_key",
        ),
    )
    op.create_index(f"ix_{_TABLE}_org_id", _TABLE, ["org_id"])
    apply_rls(_TABLE)


def downgrade() -> None:
    drop_rls(_TABLE)
    op.drop_table(_TABLE)
