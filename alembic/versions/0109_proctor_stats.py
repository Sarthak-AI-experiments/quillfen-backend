"""screening_sessions.proctor — proctoring coverage counters.

{"snapshots_analyzed": N, "frames_flagged": N, "last_check_at": iso,
 "fullscreen": bool, "second_display": bool}
Coverage is evidence too: "34 checks, 0 anomalies" tells a reviewer the clean
report was actually watched, not unmonitored.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0109_proctor_stats"
down_revision = "0108_org_lists"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("screening_sessions", sa.Column("proctor", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("screening_sessions", "proctor")
