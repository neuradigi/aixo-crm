"""Backfill workflows.webhooks permission key on existing Owner + Admin roles.

The Call webhook step (tasks/workflow-builder-contract D15) is gated by
its own key: only holders see its URL / header values or save a
workflow that has one. The key is registered into tbl_permissions by
the app-startup module-registry sweep too; this migration inserts it
directly so existing Owner + Admin roles get the grant on upgrade.
Employee and the other roles are intentionally excluded.

Revision ID: 0259_bf_workflows_webhooks_perm
Revises:     0258_workflow_goal_from_graph
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0259_bf_workflows_webhooks_perm"
down_revision: str | None = "0258_workflow_goal_from_graph"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_KEY = "workflows.webhooks"
_ROLES = ("Owner", "Admin")


def upgrade() -> None:
    op.execute(
        f"INSERT INTO tbl_permissions (key, module, description) "
        f"VALUES ('{_KEY}', 'workflows', "
        f"'See and save workflow Call webhook steps. Owner/Admin only by default.') "
        f"ON CONFLICT (key) DO NOTHING"
    )
    for role in _ROLES:
        op.execute(
            f"INSERT INTO tbl_role_permissions (role_id, permission_id) "
            f"SELECT r.id, p.id FROM tbl_roles r CROSS JOIN tbl_permissions p "
            f"WHERE r.name = '{role}' AND p.key = '{_KEY}' "
            f"ON CONFLICT DO NOTHING"
        )


def downgrade() -> None:
    op.execute(
        f"DELETE FROM tbl_role_permissions "
        f"WHERE permission_id IN (SELECT id FROM tbl_permissions WHERE key = '{_KEY}')"
    )
    op.execute(f"DELETE FROM tbl_permissions WHERE key = '{_KEY}'")
