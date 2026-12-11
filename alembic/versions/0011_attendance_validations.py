"""attendance validations: backdate, gender/hire_date/probation, holiday unique

Revision ID: 0011_attendance_validations
Revises: 0010_attendance
Create Date: 2026-05-04
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0011_attendance_validations"
down_revision: Union[str, None] = "0010_attendance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "leave_types",
        sa.Column("allow_backdate", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("users", sa.Column("gender", sa.String(), nullable=True))
    op.add_column("users", sa.Column("hire_date", sa.Date(), nullable=True))
    op.add_column("users", sa.Column("probation_days", sa.Integer(), nullable=True))
    op.create_index("holidays_date_location_uniq", "holidays", ["date", "location"], unique=True)


def downgrade() -> None:
    op.drop_index("holidays_date_location_uniq", table_name="holidays")
    op.drop_column("users", "probation_days")
    op.drop_column("users", "hire_date")
    op.drop_column("users", "gender")
    op.drop_column("leave_types", "allow_backdate")
