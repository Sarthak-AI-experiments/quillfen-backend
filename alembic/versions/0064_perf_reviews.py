"""perf_reviews — Performance reviews (Ops > Performance)

Also merges the two concurrent 0063 heads (audit_exports + comment_subject_candidate)
back into a single head so `alembic upgrade head` resolves unambiguously.

Revision ID: 0064_perf_reviews
Revises: 0063_audit_exports, 0063_comment_subject_candidate
Create Date: 2026-06-17
"""
from typing import Union, Sequence
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0064_perf_reviews"
down_revision: Union[str, Sequence[str], None] = ("0063_audit_exports", "0063_comment_subject_candidate")
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "perf_reviews",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("cycle", sa.String(), nullable=False),
        sa.Column("period", sa.String(), nullable=False, server_default="monthly"),
        sa.Column("score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("goals_met", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("goals_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("kras", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("strengths", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("focus_areas", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("reviewer_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "cycle", "period", name="perf_reviews_user_cycle_period_uq"),
    )
    op.create_index("perf_reviews_user_idx", "perf_reviews", ["user_id", "period"])


def downgrade() -> None:
    op.drop_index("perf_reviews_user_idx", table_name="perf_reviews")
    op.drop_table("perf_reviews")
