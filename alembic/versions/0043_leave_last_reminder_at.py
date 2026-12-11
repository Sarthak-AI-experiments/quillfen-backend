"""Add last_reminder_at to leave_requests for the 24h pending-approval reminder.

Stores the timestamp of the most recent reminder email sent for a pending request.
The scheduled reminder job uses `now() - greatest(last_reminder_at, created_at) >= 24h`
to decide whether to nudge approvers again.

Revision ID: 0043_leave_last_reminder_at
Revises: 0042_recruiter_member_baseline
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0043_leave_last_reminder_at"
down_revision: Union[str, None] = "0042_recruiter_member_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "leave_requests",
        sa.Column("last_reminder_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("leave_requests", "last_reminder_at")
