"""attendance_months — month-close state (Phase 3).

Close freezes the month, grades the hours ladder, snapshots the payroll
numbers per person, and emails the CSV. Re-open stays possible until payroll
runs on the 7th; closing again supersedes the export ("v2"). See the
"Attendance on Autopilot" spec (Satish, 2026-08-30).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0100_attendance_months"
down_revision = "0099_leave_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "attendance_months",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("month", sa.String(), nullable=False, unique=True),
        sa.Column("status", sa.String(), nullable=False, server_default="open"),
        sa.Column("export_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("snapshot", JSONB(), nullable=True),
        sa.Column("closed_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopened_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopen_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    # Lossy: drops close history and payroll snapshots.
    op.drop_table("attendance_months")
