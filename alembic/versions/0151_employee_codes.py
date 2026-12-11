"""Employee codes on people (continues the Zoho People 9-digit series; the appointment letter assigns the next one).

Idempotent: safe to re-run on an instance that already applied it.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0151_employee_codes"
down_revision = "0150_retention_wording"
branch_labels = None
depends_on = None


def _has_column(table, col):
    return col in {c["name"] for c in inspect(op.get_bind()).get_columns(table)}


def upgrade():
    if not _has_column("users", "employee_code"):
        op.add_column("users", sa.Column("employee_code", sa.String(40), nullable=True))
    names = {u["name"] for u in inspect(op.get_bind()).get_unique_constraints("users")} | {i["name"] for i in inspect(op.get_bind()).get_indexes("users")}
    if "uq_users_employee_code" not in names:
        op.create_unique_constraint("uq_users_employee_code", "users", ["employee_code"])


def downgrade():
    op.drop_constraint("uq_users_employee_code", "users", type_="unique")
    op.drop_column("users", "employee_code")
