"""Monthly work reports: employee-added activities + stored AI month summaries.

  work_report_activities      work an employee adds to their own month by hand
  timesheet_month_summaries   AI summary of one person's timesheets for a whole
                              month, with the fingerprint of the entries it was
                              written from (so a changed month reads as out of date)

No grants: activities ride the `work_reports` module (edit own = add to my own
month); summaries ride `timesheets` (view to read, edit to generate).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0161_report_activities_summaries"
down_revision = "0160_monthly_work_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "work_report_activities",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("activity_date", sa.Date(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("category", sa.String(40), nullable=False),
        sa.Column("project_name", sa.String(200), nullable=True),
        sa.Column("link_url", sa.String(1000), nullable=True),
        sa.Column("attachment_key", sa.String(500), nullable=True),
        sa.Column("attachment_name", sa.String(300), nullable=True),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("work_report_activities_user_month_idx", "work_report_activities", ["user_id", "month"])

    op.create_table(
        "timesheet_month_summaries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("points", JSONB(), nullable=False, server_default="[]"),
        sa.Column("source_fingerprint", sa.String(40), nullable=False),
        sa.Column("days_covered", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("entry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("covers_until", sa.Date(), nullable=True),
        sa.Column("provider", sa.String(), nullable=True),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("generated_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("timesheet_month_summaries_user_month_uniq", "timesheet_month_summaries", ["user_id", "month"], unique=True)
    op.create_index("timesheet_month_summaries_actor_idx", "timesheet_month_summaries", ["generated_by_id", "generated_at"])

def downgrade() -> None:
    op.drop_index("timesheet_month_summaries_actor_idx", table_name="timesheet_month_summaries")
    op.drop_index("timesheet_month_summaries_user_month_uniq", table_name="timesheet_month_summaries")
    op.drop_table("timesheet_month_summaries")
    op.drop_index("work_report_activities_user_month_idx", table_name="work_report_activities")
    op.drop_table("work_report_activities")
