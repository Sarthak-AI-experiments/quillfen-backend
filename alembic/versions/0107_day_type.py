"""Timesheet entries carry the day state — Full/Half replaces typed hours.

Internally 8h just means full day and 4h half; the number was fake precision.
Hours stay in the schema (derived 8/4) so totals and reports keep working.
"""
import sqlalchemy as sa
from alembic import op

revision = "0107_day_type"
down_revision = "0106_deployment_checkins"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("timesheet_entries", sa.Column("day_type", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("timesheet_entries", "day_type")
