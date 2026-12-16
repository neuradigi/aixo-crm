"""Backfill leads.own permission key on existing Admin + Employee roles.

`leads.own` puts a role's members into the round-robin pool that
assigns Meta / Google / widget / import leads. 0262 granted it to the
Owner role only, so an org's Admins and Employees never received an
inbound lead. The role templates now grant it to all three default
roles; this migration gives the existing Admin and Employee rows the
same grant. Idempotent — orgs that already granted it by hand keep a
single row.

Revision ID: 0263_bf_leads_own_admin_emp
Revises:     0262_bf_leads_own_owner_perm
Create Date: 2026-12-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0263_bf_leads_own_admin_emp"
down_revision: str | None = "0262_bf_leads_own_owner_perm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_KEY = "leads.own"
_ROLES = "('Admin', 'Employee')"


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
        f"WHERE r.name IN {_ROLES} AND p.key = '{_KEY}' "
        f"ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    # Only the Admin / Employee grants are removed — the key and the
    # Owner grant belong to 0262.
    op.execute(
        f"DELETE FROM tbl_role_permissions "
        f"WHERE role_id IN (SELECT id FROM tbl_roles WHERE name IN {_ROLES}) "
        f"AND permission_id IN (SELECT id FROM tbl_permissions WHERE key = '{_KEY}')"
    )
