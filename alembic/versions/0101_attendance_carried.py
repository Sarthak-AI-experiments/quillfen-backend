"""attendance_months.carried — post-close corrections that ride next month.

A closed month's days stay timesheet-editable for up to ~14 days (the lock
outlives the close). Late edits never rewrite the frozen month: the nightly
shadow recompute diffs fresh verdicts against the frozen ones and records the
deltas here, and the NEXT month's payroll export carries them as adjustment
lines ("+1 payable day back — Aug 27 absent → present, edited after close").
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0101_attendance_carried"
down_revision = "0100_attendance_months"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("attendance_months", sa.Column("carried", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("attendance_months", "carried")
