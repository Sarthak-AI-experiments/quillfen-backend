"""System project: "General work" — day-to-day activity needs no manual allocation (Satish 2026-09-18).

Idempotent: safe to re-run on an instance that already applied it.
"""
import uuid
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0152_system_project"
down_revision = "0151_employee_codes"
branch_labels = None
depends_on = None


def _has_column(table, col):
    return col in {c["name"] for c in inspect(op.get_bind()).get_columns(table)}


def upgrade():
    if not _has_column("projects", "is_system"):
        op.add_column("projects", sa.Column("is_system", sa.Boolean(), nullable=False, server_default="false"))
    bind = op.get_bind()
    if not bind.execute(sa.text("select 1 from projects where is_system = true limit 1")).first():
        taken = bind.execute(sa.text("select id from projects where code = 'GENERAL' and deleted_at is null")).first()
        if taken:
            bind.execute(sa.text("update projects set is_system = true, status = 'active', billable = false where id = :id"), {"id": taken[0]})
        else:
            bind.execute(sa.text("""insert into projects (id, code, name, description, status, billable, color, is_system, custom_fields)
                                   values (:id, 'GENERAL', 'General work',
                                           'Day-to-day work that is not tied to a client project. Everyone can log here — no allocation needed.',
                                           'active', false, '#8a94a6', true, '{}')"""), {"id": str(uuid.uuid4())})


def downgrade():
    op.drop_column("projects", "is_system")
