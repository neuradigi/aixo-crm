"""Backfill leads.own permission key on existing Owner roles.

`leads.own` puts a role's members into the round-robin pool that
assigns Meta / Google / widget / import leads. No default role held
it, and the Owner role is locked (no UI edit), so every inbound lead
landed Unassigned. The key is registered into tbl_permissions by the
app-startup module-registry sweep too; this migration inserts it
directly so existing Owner roles get the grant on upgrade. Admin and
Employee stay editable on the Roles page and are left to the org.

Revision ID: 0262_bf_leads_own_owner_perm
Revises:     0261_subscription_tag_rules
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0262_bf_leads_own_owner_perm"
down_revision: str | None = "0261_subscription_tag_rules"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_KEY = "leads.own"


def upgrade() -> None:
    op.execute(
        f"INSERT INTO tbl_permissions (key, module, description) "
        f"VALUES ('{_KEY}', 'leads', "
        f"'Receive round-robin lead assignments from every intake channel.') "
        f"ON CONFLICT (key) DO NOTHING"
    )
    op.execute(
        f"INSERT INTO tbl_role_permissions (role_id, permission_id) "
        f"SELECT r.id, p.id FROM tbl_roles r CROSS JOIN tbl_permissions p "
        f"WHERE r.name = 'Owner' AND r.is_system AND p.key = '{_KEY}' "
        f"ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    # Only the Owner grant is removed — the key itself predates this
    # migration and custom roles may hold it.
    op.execute(
        f"DELETE FROM tbl_role_permissions "
        f"WHERE role_id IN (SELECT id FROM tbl_roles WHERE name = 'Owner' AND is_system) "
        f"AND permission_id IN (SELECT id FROM tbl_permissions WHERE key = '{_KEY}')"
    )
