"""task_created_by — remember who created a task.

"Task completed" went to the task's assignee — usually the person who
had just completed it — and never to the person who created the task,
because a task didn't record its creator. ``tbl_tasks.created_by_id``
now holds it (NULL for tasks a workflow made); the completion bell goes
to the creator and the assignee, never to whoever marked it done.

Backfill: a task created through the Tasks API left a ``tasks.created``
audit entry carrying the creator, so existing tasks take their creator
from it where one exists. Tasks without one (made by a workflow, or by
a lead's follow-up / walk-in conversion) stay NULL.

Soft reference, no FK — same as ``assigned_to_id``.

Revision ID: 0270_task_created_by
Revises: 0269_appt_reminders_sent
Create Date: 2026-12-16 19:10:00.000000

"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0270_task_created_by"
down_revision: str | None = "0269_appt_reminders_sent"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.tasks.task_created_by")


def upgrade() -> None:
    op.add_column(
        "tbl_tasks",
        sa.Column("created_by_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    backfilled = (
        op.get_bind()
        .execute(
            sa.text(
                """
                UPDATE tbl_tasks t
                   SET created_by_id = a.user_id
                  FROM (
                        SELECT DISTINCT ON (entity_id) entity_id, org_id, user_id
                          FROM tbl_audit_logs
                         WHERE action = 'tasks.created'
                           AND entity_type = 'task'
                           AND user_id IS NOT NULL
                         ORDER BY entity_id, created_at
                       ) a
                 WHERE a.entity_id = t.id
                   AND a.org_id = t.org_id
                """
            )
        )
        .rowcount
    )
    logger.info("task_created_by backfilled=%d", backfilled)


def downgrade() -> None:
    op.drop_column("tbl_tasks", "created_by_id")
