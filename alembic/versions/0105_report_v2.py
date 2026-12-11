"""report v2 — versioned report document + shareable view-only link.

sessions.report: the typed, versioned report doc (schema_version 2):
canonical competencies with anchors/evidence, strengths/concerns/next-round
probes, deterministic communication analytics, integrity trust score,
per-JD percentile. Legacy columns (overall_score, topic_scores, summary)
stay populated for list views and back-compat.

sessions.share_token_hash: sha256 of the view-only report link token.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0105_report_v2"
down_revision = "0104_bench_demolition"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("screening_sessions", sa.Column("report", postgresql.JSONB(), nullable=True))
    op.add_column("screening_sessions",
                  sa.Column("share_token_hash", sa.String(), nullable=True, unique=True))


def downgrade() -> None:
    op.drop_column("screening_sessions", "share_token_hash")
    op.drop_column("screening_sessions", "report")
