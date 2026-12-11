"""Drop users.role column. Profiles are now the single source of truth for authorization;
keeping role around invites drift between the two systems.

Backfill safety: 0021 already populated users.profile_id from role. Any user whose
profile_id is still NULL at this point would lose all access — guard against that here.

Revision ID: 0022_drop_users_role
Revises: 0021_profiles_permissions
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0022_drop_users_role"
down_revision: Union[str, None] = "0021_profiles_permissions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()

    # Safety net: any user without a profile_id at this point would lose all
    # authorization once role is gone. Re-run the role→profile backfill from 0021
    # so we don't silently lock anyone out.
    bind.execute(sa.text("""
        UPDATE users u
        SET profile_id = p.id
        FROM profiles p
        WHERE u.profile_id IS NULL
          AND p.is_system = true
          AND p.name = CASE u.role
              WHEN 'admin' THEN 'Administrator'
              WHEN 'manager' THEN 'Manager'
              WHEN 'member' THEN 'Member'
              WHEN 'candidate' THEN 'Candidate'
              ELSE 'Member'
          END
    """))

    op.drop_index("users_role_idx", table_name="users")
    op.drop_column("users", "role")


def downgrade() -> None:
    op.add_column(
        "users",
        sa.Column("role", sa.String(), nullable=False, server_default="member"),
    )
    op.create_index("users_role_idx", "users", ["role"])

    # Best-effort restore: derive role from profile name.
    bind = op.get_bind()
    bind.execute(sa.text("""
        UPDATE users u
        SET role = CASE p.name
            WHEN 'Administrator' THEN 'admin'
            WHEN 'Manager' THEN 'manager'
            WHEN 'Member' THEN 'member'
            WHEN 'Candidate' THEN 'candidate'
            ELSE 'member'
        END
        FROM profiles p
        WHERE u.profile_id = p.id
    """))
