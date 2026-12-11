"""timesheets.last_review_nudge_at — stale-review escalation stamp (Rails phase 3).

The escalation job re-nudges approvers about submissions pending > 48h, at most
once per 24h; this column is the once-per-24h gate.

Revision ID: 0070_timesheet_review_nudge
Revises: 0069_email_outbox
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0070_timesheet_review_nudge"
down_revision: Union[str, None] = "0069_email_outbox"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("timesheets", sa.Column("last_review_nudge_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("timesheets", "last_review_nudge_at")
