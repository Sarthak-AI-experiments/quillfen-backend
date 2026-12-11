"""screening_sessions.candidate_feedback — exit survey + hint usage summary.

{"rating": 1-5, "comment": str, "submitted_at": iso}
Candidate NPS for the screening process itself — the number that sells the
process internally.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0113_candidate_feedback"
down_revision = "0112_days_first"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("screening_sessions",
                  sa.Column("candidate_feedback", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("screening_sessions", "candidate_feedback")
