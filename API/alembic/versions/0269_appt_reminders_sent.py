"""appt_reminders_sent — remember which reminders an appointment got.

The reminder sweep ran every 15 minutes over a ±30-minute window and
kept no record of what it had sent, so the same "in 1h" reminder went
out on three or four ticks and short reminders (5 / 10 minutes) landed
after the appointment had started. The sweep now runs every minute and
claims each reminder before sending it by adding its offset (minutes
before the start) to ``tbl_appointments.reminders_sent_minutes``; a
reschedule clears the list so the new time gets its reminders.

No backfill: the sweep only looks a few minutes back, so reminders
whose time has already passed are never picked up again.

Revision ID: 0269_appt_reminders_sent
Revises: 0268_fix_stale_system_seeds
Create Date: 2026-12-16 19:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0269_appt_reminders_sent"
down_revision: str | None = "0268_fix_stale_system_seeds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tbl_appointments",
        sa.Column(
            "reminders_sent_minutes",
            postgresql.ARRAY(sa.Integer()),
            nullable=False,
            server_default=sa.text("'{}'::integer[]"),
        ),
    )


def downgrade() -> None:
    op.drop_column("tbl_appointments", "reminders_sent_minutes")
