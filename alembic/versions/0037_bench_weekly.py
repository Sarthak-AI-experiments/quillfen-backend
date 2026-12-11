"""bench weekly tracking + users.is_on_bench

Revision ID: 0037_bench_weekly
Revises: 0036_timesheet_feedback
Create Date: 2026-05-22
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0037_bench_weekly"
down_revision: Union[str, None] = "0036_timesheet_feedback"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Mark internal employees as on-bench. External candidates have their own
    # BenchEntry table; this flag is only for users.
    op.add_column(
        "users",
        sa.Column("is_on_bench", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("users_is_on_bench_idx", "users", ["is_on_bench"])

    # Weekly training-readiness tracking. Polymorphic on subject — exactly one
    # of user_id / candidate_id must be set. Mentor is per-entry so it can
    # rotate week-to-week.
    op.create_table(
        "bench_weekly_entries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True),
        sa.Column("week_start", sa.Date(), nullable=False),  # Monday of the week
        sa.Column("assigned_mentor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column(
            "status", sa.String(), nullable=False,
            server_default=sa.text("'draft'"),
        ),
        # draft | submitted | manager_feedback | mentor_verified | mentor_rejected

        # Step 1 — resource self-update
        sa.Column("resource_targets", sa.Text(), nullable=True),
        sa.Column("resource_progress", sa.Text(), nullable=True),
        sa.Column("resource_summary", sa.Text(), nullable=True),
        sa.Column("resource_blockers", sa.Text(), nullable=True),

        # Step 2 — management feedback
        sa.Column("manager_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("manager_feedback", sa.Text(), nullable=True),
        sa.Column("manager_remarks", sa.Text(), nullable=True),
        sa.Column("manager_readiness", sa.String(), nullable=True),  # ready | not_ready | needs_improvement

        # Step 3 — mentor verification
        sa.Column("mentor_remarks", sa.Text(), nullable=True),
        sa.Column("mentor_recommendations", sa.Text(), nullable=True),
        sa.Column("mentor_decision", sa.String(), nullable=True),  # approve | reject

        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("manager_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("mentor_at", sa.DateTime(timezone=True), nullable=True),

        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),

        # Exactly one subject
        sa.CheckConstraint(
            "((user_id IS NOT NULL)::int + (candidate_id IS NOT NULL)::int) = 1",
            name="bench_weekly_entries_subject_chk",
        ),
    )
    # One entry per subject per week.
    op.create_index(
        "bench_weekly_user_week_uniq", "bench_weekly_entries",
        ["user_id", "week_start"], unique=True,
        postgresql_where=sa.text("user_id IS NOT NULL"),
    )
    op.create_index(
        "bench_weekly_candidate_week_uniq", "bench_weekly_entries",
        ["candidate_id", "week_start"], unique=True,
        postgresql_where=sa.text("candidate_id IS NOT NULL"),
    )
    op.create_index("bench_weekly_status_idx", "bench_weekly_entries", ["status"])
    op.create_index("bench_weekly_mentor_idx", "bench_weekly_entries", ["assigned_mentor_id", "status"])


def downgrade() -> None:
    op.drop_index("bench_weekly_mentor_idx", table_name="bench_weekly_entries")
    op.drop_index("bench_weekly_status_idx", table_name="bench_weekly_entries")
    op.drop_index("bench_weekly_candidate_week_uniq", table_name="bench_weekly_entries")
    op.drop_index("bench_weekly_user_week_uniq", table_name="bench_weekly_entries")
    op.drop_table("bench_weekly_entries")
    op.drop_index("users_is_on_bench_idx", table_name="users")
    op.drop_column("users", "is_on_bench")
