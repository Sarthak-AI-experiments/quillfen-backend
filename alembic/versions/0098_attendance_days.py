"""attendance_days — the derived attendance register.

Phase 1 of the leave/attendance rebuild ("Attendance on Autopilot", the product owner,
2026-08-30). Attendance today lives in a Google Sheet HR fills by hand; this
table replaces it with a nightly-derived verdict per person per day, computed
from the timesheet daily-update signal + approved leave + the holiday
calendar. The `finalized` flag is Phase 3's month-close freeze; `override_*`
columns are HR's logged exception path. Runs in parallel with the Sheet
through the October and November closes before the Sheet retires.
"""
from alembic import op
import sqlalchemy as sa

revision = "0098_attendance_days"
down_revision = "0097_document_pending_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "attendance_days",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("decided_by", sa.String(), nullable=False, server_default="derived"),
        sa.Column("provisional", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("finalized", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("leave_request_id", sa.String(), sa.ForeignKey("leave_requests.id", ondelete="SET NULL"), nullable=True),
        sa.Column("override_reason", sa.Text(), nullable=True),
        sa.Column("override_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("attendance_days_user_day_uniq", "attendance_days", ["user_id", "day"], unique=True)
    op.create_index("attendance_days_day_idx", "attendance_days", ["day"])


def downgrade() -> None:
    # Lossy: drops all derived verdicts and any HR overrides. The derive job
    # can rebuild verdicts, but override reasons are gone.
    op.drop_index("attendance_days_day_idx", table_name="attendance_days")
    op.drop_index("attendance_days_user_day_uniq", table_name="attendance_days")
    op.drop_table("attendance_days")
