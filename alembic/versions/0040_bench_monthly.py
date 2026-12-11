"""bench_monthly_summaries

Revision ID: 0040_bench_monthly
Revises: 0039_deployed_resources
Create Date: 2026-05-22
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0040_bench_monthly"
down_revision: Union[str, None] = "0039_deployed_resources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bench_monthly_summaries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True),
        sa.Column("month", sa.Date(), nullable=False),  # first of month
        # Aggregated stats: weeks_submitted, weeks_approved, mocks_completed,
        # mocks_passed, avg_mock_score, readiness_distribution, etc.
        sa.Column("auto_payload", sa.JSON(), nullable=True),
        sa.Column("manager_notes", sa.Text(), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "((user_id IS NOT NULL)::int + (candidate_id IS NOT NULL)::int) = 1",
            name="bench_monthly_summaries_subject_chk",
        ),
    )
    op.create_index(
        "bench_monthly_user_month_uniq", "bench_monthly_summaries",
        ["user_id", "month"], unique=True,
        postgresql_where=sa.text("user_id IS NOT NULL"),
    )
    op.create_index(
        "bench_monthly_cand_month_uniq", "bench_monthly_summaries",
        ["candidate_id", "month"], unique=True,
        postgresql_where=sa.text("candidate_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("bench_monthly_cand_month_uniq", table_name="bench_monthly_summaries")
    op.drop_index("bench_monthly_user_month_uniq", table_name="bench_monthly_summaries")
    op.drop_table("bench_monthly_summaries")
