"""mock_interviews table

Revision ID: 0038_mock_interviews
Revises: 0037_bench_weekly
Create Date: 2026-05-22

Note: This is a separate table from `interviews`. The existing Interview model
is candidate-focused (linked to engagements, hiring stages). Mocks are a bench
training artifact — separate concept, separate table.
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0038_mock_interviews"
down_revision: Union[str, None] = "0037_bench_weekly"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mock_interviews",
        sa.Column("id", sa.String(), primary_key=True),
        # Subject: same polymorphic shape as bench_weekly_entries.
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True),
        # Optional link to the weekly entry it counts towards.
        sa.Column(
            "bench_weekly_entry_id", sa.String(),
            sa.ForeignKey("bench_weekly_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("mock_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("mode", sa.String(), nullable=True),  # in_person | video | phone
        sa.Column("domain_skill", sa.String(), nullable=True),  # 'python', 'system_design', etc.
        sa.Column("panel_member_ids", sa.JSON(), nullable=True),  # JSON array of user ids
        sa.Column("status", sa.String(), nullable=False, server_default=sa.text("'pending'")),
        # pending | completed | qualified | needs_improvement | rejected
        sa.Column("score", sa.Float(), nullable=True),  # 0-10
        sa.Column("panel_feedback", sa.Text(), nullable=True),
        sa.Column("improvement_areas", sa.Text(), nullable=True),
        sa.Column("final_recommendation", sa.Text(), nullable=True),

        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),

        sa.CheckConstraint(
            "((user_id IS NOT NULL)::int + (candidate_id IS NOT NULL)::int) = 1",
            name="mock_interviews_subject_chk",
        ),
    )
    op.create_index("mock_interviews_user_idx", "mock_interviews", ["user_id", "mock_date"])
    op.create_index("mock_interviews_candidate_idx", "mock_interviews", ["candidate_id", "mock_date"])
    op.create_index("mock_interviews_status_idx", "mock_interviews", ["status"])
    op.create_index("mock_interviews_bench_entry_idx", "mock_interviews", ["bench_weekly_entry_id"])


def downgrade() -> None:
    op.drop_index("mock_interviews_bench_entry_idx", table_name="mock_interviews")
    op.drop_index("mock_interviews_status_idx", table_name="mock_interviews")
    op.drop_index("mock_interviews_candidate_idx", table_name="mock_interviews")
    op.drop_index("mock_interviews_user_idx", table_name="mock_interviews")
    op.drop_table("mock_interviews")
