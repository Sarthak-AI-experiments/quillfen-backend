"""Departments and designations become predefined lists.

Backfills from the distinct free-text values already on users, so nothing is
re-entered — typo variants get merged by hand on Settings → Organization.
"""
import uuid

import sqlalchemy as sa
from alembic import op

revision = "0108_org_lists"
down_revision = "0107_day_type"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "departments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("head_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_table(
        "designations",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("default_profile_id", sa.String(), sa.ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.add_column("users", sa.Column("department_id", sa.String(), nullable=True))
    op.add_column("users", sa.Column("designation_id", sa.String(), nullable=True))
    op.create_foreign_key("users_department_id_fkey", "users", "departments",
                          ["department_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("users_designation_id_fkey", "users", "designations",
                          ["designation_id"], ["id"], ondelete="SET NULL")

    # Backfill: every distinct in-use value becomes a list entry, users linked.
    conn = op.get_bind()
    for table, col in (("departments", "department"), ("designations", "designation")):
        rows = conn.execute(sa.text(
            f"SELECT DISTINCT trim({col}) FROM users WHERE {col} IS NOT NULL AND trim({col}) <> ''"
        )).fetchall()
        for (name,) in rows:
            new_id = str(uuid.uuid4())
            conn.execute(sa.text(f"INSERT INTO {table} (id, name) VALUES (:i, :n) ON CONFLICT (name) DO NOTHING"),
                         {"i": new_id, "n": name})
            conn.execute(sa.text(
                f"UPDATE users SET {col}_id = (SELECT id FROM {table} WHERE name = :n) WHERE trim({col}) = :n"
            ), {"n": name})


def downgrade() -> None:
    op.drop_constraint("users_designation_id_fkey", "users", type_="foreignkey")
    op.drop_constraint("users_department_id_fkey", "users", type_="foreignkey")
    op.drop_column("users", "designation_id")
    op.drop_column("users", "department_id")
    op.drop_table("designations")
    op.drop_table("departments")
