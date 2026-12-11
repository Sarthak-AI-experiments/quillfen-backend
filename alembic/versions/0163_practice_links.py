"""Shareable practice links (no email).

A `practice_links` row is one open door onto a requirement's practice call:
the admin copies the link once and circulates it (WhatsApp, a notice board);
anyone who opens it types their name, phone and organisation and is dropped
straight into the call. Each join creates an ordinary practice session — the
list, the report and the coaching verdict are unchanged — stamped with the
link it came through so uses can be counted and capped.

Why: invite emails to a batch of 21 Gmail addresses (2026-11-19) were all
accepted by SES but most never surfaced in an inbox.
"""
import sqlalchemy as sa
from alembic import op

revision = "0163_practice_links"
down_revision = "0162_jd_interview_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "practice_links",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("slug", sa.String(), nullable=False, unique=True),
        sa.Column("jd_id", sa.String(), sa.ForeignKey("job_descriptions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column("voice", sa.String(), nullable=True),
        sa.Column("max_duration_min", sa.Integer(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=True),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_practice_links_jd_id", "practice_links", ["jd_id"])
    op.add_column("screening_sessions", sa.Column(
        "practice_link_id", sa.String(),
        sa.ForeignKey("practice_links.id", ondelete="SET NULL"), nullable=True))
    op.create_index("ix_screening_sessions_practice_link_id", "screening_sessions", ["practice_link_id"])


def downgrade() -> None:
    op.drop_index("ix_screening_sessions_practice_link_id", table_name="screening_sessions")
    op.drop_column("screening_sessions", "practice_link_id")
    op.drop_index("ix_practice_links_jd_id", table_name="practice_links")
    op.drop_table("practice_links")
