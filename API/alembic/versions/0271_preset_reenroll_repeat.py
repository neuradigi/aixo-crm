"""preset_reenroll_repeat — repeating preset events run every time.

Every preset workflow was seeded "once per contact". For events counted
per person that recur — a second appointment, next year's birthday,
another task — that silenced every one after the first: a customer got
a booking confirmation and reminders only for their first appointment
ever, and a birthday wish only once. The presets on those events now
run every time ("Always allow"); each event carries its own id, so a
replayed delivery is still dropped. Lead / invoice presets keep "once"
(already counted per lead / invoice).

Only untouched copies (``current_version = 1``) still on "once" change;
a preset someone edited keeps its setting.

Downgrade puts those copies back on "once".

Revision ID: 0271_preset_reenroll_repeat
Revises: 0270_task_created_by
Create Date: 2026-12-16 20:00:00.000000

"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0271_preset_reenroll_repeat"
down_revision: str | None = "0270_task_created_by"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.workflows.preset_reenroll_repeat")

_PRESET_CATEGORY = "Preset Workflow"
_REPEATING_EVENTS = [
    "appointment.booked",
    "appointment.reminder_24h",
    "appointment.reminder_1h",
    "contact.birthday",
    "task.assigned",
    "task.completed",
]

_SWITCH = sa.text(
    """
    UPDATE tbl_workflows
       SET re_enrollment_rule = CAST(:to_rule AS workflow_re_enrollment_rule),
           updated_at = now()
     WHERE category = :category
       AND current_version = 1
       AND re_enrollment_rule = CAST(:from_rule AS workflow_re_enrollment_rule)
       AND enabled_event_types && CAST(:events AS text[])
    """
)


def _switch(from_rule: str, to_rule: str) -> int:
    return (
        op.get_bind()
        .execute(
            _SWITCH,
            {
                "category": _PRESET_CATEGORY,
                "from_rule": from_rule,
                "to_rule": to_rule,
                "events": _REPEATING_EVENTS,
            },
        )
        .rowcount
    )


def upgrade() -> None:
    logger.info("preset_reenroll_repeat switched=%d", _switch("once", "never"))


def downgrade() -> None:
    logger.info("preset_reenroll_repeat restored=%d", _switch("never", "once"))
