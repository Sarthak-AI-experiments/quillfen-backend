"""screening_sessions.identity_check — face-verification verdict.

JSONB: {status: verified|mismatch|no_reference|no_face|error|skipped,
        confidence: 0-100, people_count, checked_at, notes}. Reference photo,
selfie and mid-interview snapshots live in screening_media (kinds
reference|selfie|snapshot); integrity_flags entries may carry a media_id
pointing at the frame that proves them.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0078_screening_identity"
down_revision = "0077_screening_schedule"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("screening_sessions",
                  sa.Column("identity_check", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("screening_sessions", "identity_check")
