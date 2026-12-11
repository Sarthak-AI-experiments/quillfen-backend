"""Undo the system project (team feedback 2026-09-18: a project acts as a team; allocation happens at user creation
or onboarding instead of a catch-all). Removes the seeded 'General work' project when nothing was logged to it and
drops the flag. Idempotent.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0153_drop_system_project"
down_revision = "0152_system_project"
branch_labels = None
depends_on = None


def _has_column(table, col):
    return col in {c["name"] for c in inspect(op.get_bind()).get_columns(table)}


def upgrade():
    bind = op.get_bind()
    if _has_column("projects", "is_system"):
        # only an unused seed is removed; a project someone logged to stays as an ordinary project
        bind.execute(sa.text("""delete from projects p where p.is_system = true
                                and not exists (select 1 from timesheet_entries e where e.project_id = p.id)
                                and not exists (select 1 from project_members m where m.project_id = p.id)"""))
        bind.execute(sa.text("update projects set is_system = false where is_system = true"))
        op.drop_column("projects", "is_system")


def downgrade():
    op.add_column("projects", sa.Column("is_system", sa.Boolean(), nullable=False, server_default="false"))
