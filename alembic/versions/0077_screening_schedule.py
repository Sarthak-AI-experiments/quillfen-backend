"""screening_sessions.scheduled_at — optional interview slot.

Unscheduled invites stay join-anytime within the TTL; a scheduled session
shows the slot in the invite email and the candidate lobby, and the join
gate opens 10 minutes before the slot.
"""
from alembic import op
import sqlalchemy as sa

revision = "0077_screening_schedule"
down_revision = "0076_ai_screener"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("screening_sessions",
                  sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("screening_sessions", "scheduled_at")
