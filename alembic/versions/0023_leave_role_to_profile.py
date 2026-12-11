"""Rename leave-policy/leave-type role columns to profile.

- leave_types.role_restriction -> profile_restriction
- leave_policies.l1_approver_role -> l1_approver_profile
- leave_policies.l2_approver_role -> l2_approver_profile
- approver_kind value "role" -> "profile"

Translates legacy role string values (admin/manager/member/candidate) to the
matching system profile names (Administrator/Manager/Member/Candidate). Other
values are preserved as-is so admins who already typed profile names keep working.
"""
from alembic import op
import sqlalchemy as sa


revision = "0023_leave_role_to_profile"
down_revision = "0022_drop_users_role"
branch_labels = None
depends_on = None


_ROLE_TO_PROFILE_SQL = """
    CASE
        WHEN trim(part) ILIKE 'admin'     THEN 'Administrator'
        WHEN trim(part) ILIKE 'manager'   THEN 'Manager'
        WHEN trim(part) ILIKE 'member'    THEN 'Member'
        WHEN trim(part) ILIKE 'candidate' THEN 'Candidate'
        ELSE trim(part)
    END
"""


def upgrade() -> None:
    bind = op.get_bind()

    # ── leave_types ──
    op.alter_column("leave_types", "role_restriction", new_column_name="profile_restriction")
    bind.execute(sa.text(f"""
        UPDATE leave_types
        SET profile_restriction = (
            SELECT string_agg({_ROLE_TO_PROFILE_SQL}, ',')
            FROM unnest(string_to_array(profile_restriction, ',')) AS part
        )
        WHERE profile_restriction IS NOT NULL AND profile_restriction <> ''
    """))

    # ── leave_policies ──
    op.alter_column("leave_policies", "l1_approver_role", new_column_name="l1_approver_profile")
    op.alter_column("leave_policies", "l2_approver_role", new_column_name="l2_approver_profile")

    # Translate single role values stored in those columns
    for col in ("l1_approver_profile", "l2_approver_profile"):
        bind.execute(sa.text(f"""
            UPDATE leave_policies
            SET {col} = CASE lower({col})
                WHEN 'admin'     THEN 'Administrator'
                WHEN 'manager'   THEN 'Manager'
                WHEN 'member'    THEN 'Member'
                WHEN 'candidate' THEN 'Candidate'
                ELSE {col}
            END
            WHERE {col} IS NOT NULL
        """))

    # Translate the approver_kind discriminator: "role" -> "profile"
    bind.execute(sa.text("""
        UPDATE leave_policies SET l1_approver_kind = 'profile' WHERE l1_approver_kind = 'role';
    """))
    bind.execute(sa.text("""
        UPDATE leave_policies SET l2_approver_kind = 'profile' WHERE l2_approver_kind = 'role';
    """))


def downgrade() -> None:
    bind = op.get_bind()

    bind.execute(sa.text("""
        UPDATE leave_policies SET l1_approver_kind = 'role' WHERE l1_approver_kind = 'profile';
    """))
    bind.execute(sa.text("""
        UPDATE leave_policies SET l2_approver_kind = 'role' WHERE l2_approver_kind = 'profile';
    """))

    op.alter_column("leave_policies", "l2_approver_profile", new_column_name="l2_approver_role")
    op.alter_column("leave_policies", "l1_approver_profile", new_column_name="l1_approver_role")
    op.alter_column("leave_types", "profile_restriction", new_column_name="role_restriction")
