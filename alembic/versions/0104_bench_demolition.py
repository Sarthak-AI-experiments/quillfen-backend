"""Drop the dead bench tables — the roster replaced them.

Satish, 2026-08-30: "Do we have any old pages which are not useful? We should
remove them." Prod-verified dead before dropping: bench_entries 5 rows (none
in 30d), bench_weekly_entries 7 (none in 30d), bench_monthly_summaries 0,
users.is_on_bench 0 flagged (written by People, read by nothing),
mock_interviews.bench_weekly_entry_id pointing into the dropped table.
client_holidays and resource_feedback KEEP their (empty) tables pending the
deployed-feedback redesign — only their routers/pages retired.

Downgrade recreates the schema faithfully from 0016/0037/0038/0040, indexes
included — CI validates `downgrade base` (the 0102 lesson, twice learned).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0104_bench_demolition"
down_revision = "0103_resources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("mock_interviews_bench_entry_idx", table_name="mock_interviews")
    op.drop_column("mock_interviews", "bench_weekly_entry_id")

    op.drop_index("bench_monthly_user_month_uniq", table_name="bench_monthly_summaries")
    op.drop_index("bench_monthly_cand_month_uniq", table_name="bench_monthly_summaries")
    op.drop_table("bench_monthly_summaries")

    op.drop_index("bench_weekly_mentor_idx", table_name="bench_weekly_entries")
    op.drop_index("bench_weekly_status_idx", table_name="bench_weekly_entries")
    op.drop_index("bench_weekly_candidate_week_uniq", table_name="bench_weekly_entries")
    op.drop_index("bench_weekly_user_week_uniq", table_name="bench_weekly_entries")
    op.drop_table("bench_weekly_entries")

    op.drop_index("users_is_on_bench_idx", table_name="users")
    op.drop_column("users", "is_on_bench")

    op.drop_index("bench_entries_custom_fields_gin_idx", table_name="bench_entries")
    op.drop_index("bench_entries_status_idx", table_name="bench_entries")
    op.drop_index("bench_entries_candidate_uniq", table_name="bench_entries")
    op.drop_table("bench_entries")


def downgrade() -> None:
    # Faithful recreation (empty) of 0016 / 0037 / 0038-column / 0040.
    op.create_table(
        "bench_entries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="available"),
        sa.Column("availability_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rate_expectation", sa.Float(), nullable=True),
        sa.Column("rate_currency", sa.String(), nullable=True),
        sa.Column("bench_notes", sa.Text(), nullable=True),
        sa.Column("added_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("bench_entries_candidate_uniq", "bench_entries", ["candidate_id"], unique=True)
    op.create_index("bench_entries_status_idx", "bench_entries", ["status"])
    op.create_index("bench_entries_custom_fields_gin_idx", "bench_entries", ["custom_fields"], postgresql_using="gin")

    op.add_column("users", sa.Column("is_on_bench", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index("users_is_on_bench_idx", "users", ["is_on_bench"])

    op.create_table(
        "bench_weekly_entries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("assigned_mentor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default=sa.text("'draft'")),
        sa.Column("resource_targets", sa.Text(), nullable=True),
        sa.Column("resource_progress", sa.Text(), nullable=True),
        sa.Column("resource_summary", sa.Text(), nullable=True),
        sa.Column("resource_blockers", sa.Text(), nullable=True),
        sa.Column("manager_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("manager_feedback", sa.Text(), nullable=True),
        sa.Column("manager_remarks", sa.Text(), nullable=True),
        sa.Column("manager_readiness", sa.String(), nullable=True),
        sa.Column("mentor_remarks", sa.Text(), nullable=True),
        sa.Column("mentor_recommendations", sa.Text(), nullable=True),
        sa.Column("mentor_decision", sa.String(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("manager_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("mentor_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "((user_id IS NOT NULL)::int + (candidate_id IS NOT NULL)::int) = 1",
            name="bench_weekly_entries_subject_chk",
        ),
    )
    op.create_index("bench_weekly_user_week_uniq", "bench_weekly_entries",
                    ["user_id", "week_start"], unique=True,
                    postgresql_where=sa.text("user_id IS NOT NULL"))
    op.create_index("bench_weekly_candidate_week_uniq", "bench_weekly_entries",
                    ["candidate_id", "week_start"], unique=True,
                    postgresql_where=sa.text("candidate_id IS NOT NULL"))
    op.create_index("bench_weekly_status_idx", "bench_weekly_entries", ["status"])
    op.create_index("bench_weekly_mentor_idx", "bench_weekly_entries", ["assigned_mentor_id", "status"])

    op.create_table(
        "bench_monthly_summaries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("auto_payload", sa.JSON(), nullable=True),
        sa.Column("manager_notes", sa.Text(), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "((user_id IS NOT NULL)::int + (candidate_id IS NOT NULL)::int) = 1",
            name="bench_monthly_summaries_subject_chk",
        ),
    )
    op.create_index("bench_monthly_user_month_uniq", "bench_monthly_summaries",
                    ["user_id", "month"], unique=True,
                    postgresql_where=sa.text("user_id IS NOT NULL"))
    op.create_index("bench_monthly_cand_month_uniq", "bench_monthly_summaries",
                    ["candidate_id", "month"], unique=True,
                    postgresql_where=sa.text("candidate_id IS NOT NULL"))

    op.add_column("mock_interviews", sa.Column(
        "bench_weekly_entry_id", sa.String(),
        sa.ForeignKey("bench_weekly_entries.id", ondelete="SET NULL"), nullable=True))
    op.create_index("mock_interviews_bench_entry_idx", "mock_interviews", ["bench_weekly_entry_id"])
