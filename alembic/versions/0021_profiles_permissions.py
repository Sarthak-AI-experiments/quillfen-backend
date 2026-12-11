"""profiles, profile_permissions, permission_sets, user_permission_sets; backfill users.profile_id from role.

Revision ID: 0021_profiles_permissions
Revises: 0020_run_html_tpl
"""
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa


revision: str = "0021_profiles_permissions"
down_revision: Union[str, None] = "0020_run_html_tpl"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Mirror of permissions_registry.MODULES — duplicated here so the migration
# remains valid even if the registry constants change later.
MODULES = (
    "leads", "companies", "candidates", "jds", "tasks", "projects", "timesheets",
    "interviews", "engagements", "conversions", "messages", "meetings", "documents",
    "activities", "cadences", "reports", "notifications", "leaves", "holidays",
    "attendance", "onboarding", "lms", "bench", "resume_templates", "resume_analyzer",
    "users", "profiles", "settings",
)
ACTIONS = ("view", "create", "edit", "delete", "export")


# Defaults derived from existing role-based behavior. Admin gets bypass at runtime,
# but we still seed an "Administrator" profile for parity / auditability.
def _admin_perms():
    return [(m, a, "all") for m in MODULES for a in ACTIONS]


def _manager_perms():
    perms = []
    admin_only = {"users", "profiles", "settings"}
    for m in MODULES:
        if m in admin_only:
            continue
        perms.append((m, "view", "all"))
        perms.append((m, "create", "team"))
        perms.append((m, "edit", "team"))
        perms.append((m, "delete", "team"))
        perms.append((m, "export", "team"))
    return perms


def _member_perms():
    perms = []
    restricted = {"users", "profiles", "settings", "reports"}
    for m in MODULES:
        if m in restricted:
            continue
        perms.append((m, "view", "own"))
        perms.append((m, "create", "own"))
        perms.append((m, "edit", "own"))
        perms.append((m, "delete", "own"))
        perms.append((m, "export", "none"))
    return perms


def _candidate_perms():
    # Candidates only access onboarding flow
    return [
        ("onboarding", "view", "own"),
        ("onboarding", "edit", "own"),
    ]


SYSTEM_PROFILES = [
    ("Administrator", "Full access to all modules and actions", _admin_perms),
    ("Manager", "Team-scoped access across operational modules", _manager_perms),
    ("Member", "Self-scoped access to operational modules", _member_perms),
    ("Candidate", "Onboarding-only access", _candidate_perms),
]

ROLE_TO_PROFILE = {
    "admin": "Administrator",
    "manager": "Manager",
    "member": "Member",
    "candidate": "Candidate",
}


def upgrade() -> None:
    op.create_table(
        "profiles",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False, unique=True),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("profiles_name_idx", "profiles", ["name"])

    op.create_table(
        "profile_permissions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("profile_id", sa.String(), sa.ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("module", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False, server_default="none"),
        sa.UniqueConstraint("profile_id", "module", "action", name="uq_profile_module_action"),
    )
    op.create_index("profile_permissions_profile_idx", "profile_permissions", ["profile_id"])

    op.create_table(
        "permission_sets",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False, unique=True),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "permission_set_permissions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("set_id", sa.String(), sa.ForeignKey("permission_sets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("module", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False, server_default="none"),
        sa.UniqueConstraint("set_id", "module", "action", name="uq_set_module_action"),
    )
    op.create_index("permission_set_permissions_set_idx", "permission_set_permissions", ["set_id"])

    op.create_table(
        "user_permission_sets",
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("set_id", sa.String(), sa.ForeignKey("permission_sets.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.add_column("users", sa.Column("profile_id", sa.String(), sa.ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True))
    op.create_index("users_profile_id_idx", "users", ["profile_id"])

    # --- Seed system profiles + their permissions, then backfill users.profile_id ---
    bind = op.get_bind()
    profile_ids: dict[str, str] = {}

    for name, description, perms_fn in SYSTEM_PROFILES:
        pid = str(uuid.uuid4())
        profile_ids[name] = pid
        bind.execute(
            sa.text(
                "INSERT INTO profiles (id, name, description, is_system) "
                "VALUES (:id, :name, :description, true)"
            ),
            {"id": pid, "name": name, "description": description},
        )
        for module, action, scope in perms_fn():
            bind.execute(
                sa.text(
                    "INSERT INTO profile_permissions (id, profile_id, module, action, scope) "
                    "VALUES (:id, :pid, :m, :a, :s)"
                ),
                {"id": str(uuid.uuid4()), "pid": pid, "m": module, "a": action, "s": scope},
            )

    for role, profile_name in ROLE_TO_PROFILE.items():
        bind.execute(
            sa.text("UPDATE users SET profile_id = :pid WHERE role = :role AND profile_id IS NULL"),
            {"pid": profile_ids[profile_name], "role": role},
        )


def downgrade() -> None:
    op.drop_index("users_profile_id_idx", table_name="users")
    op.drop_column("users", "profile_id")
    op.drop_table("user_permission_sets")
    op.drop_index("permission_set_permissions_set_idx", table_name="permission_set_permissions")
    op.drop_table("permission_set_permissions")
    op.drop_table("permission_sets")
    op.drop_index("profile_permissions_profile_idx", table_name="profile_permissions")
    op.drop_table("profile_permissions")
    op.drop_index("profiles_name_idx", table_name="profiles")
    op.drop_table("profiles")
