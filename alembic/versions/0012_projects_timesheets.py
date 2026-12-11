"""projects, project_members, timesheets, timesheet_entries, timesheet_steps

Revision ID: 0012_projects_timesheets
Revises: 0011_attendance_validations
Create Date: 2026-05-04
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0012_projects_timesheets"
down_revision: Union[str, None] = "0011_attendance_validations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("code", sa.String(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("client_company_id", sa.String(), sa.ForeignKey("companies.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("billable", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("default_hourly_rate", sa.Float(), nullable=True),
        sa.Column("color", sa.String(), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("projects_code_idx", "projects", ["code"])
    op.create_index("projects_status_idx", "projects", ["status"])
    op.create_index("projects_client_idx", "projects", ["client_company_id"])
    op.create_index("projects_custom_fields_gin_idx", "projects", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "project_members",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(), nullable=False, server_default="member"),
        sa.Column("allocation_pct", sa.Float(), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("assigned_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.create_index("project_members_proj_user_uniq", "project_members", ["project_id", "user_id"], unique=True)
    op.create_index("project_members_user_idx", "project_members", ["user_id"])

    op.create_table(
        "timesheets",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approver_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("total_hours", sa.Float(), nullable=False, server_default="0"),
        sa.Column("locked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("timesheets_user_period_uniq", "timesheets", ["user_id", "period_start"], unique=True)
    op.create_index("timesheets_status_idx", "timesheets", ["status"])
    op.create_index("timesheets_approver_idx", "timesheets", ["approver_id"])
    op.create_index("timesheets_custom_fields_gin_idx", "timesheets", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "timesheet_entries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("timesheet_id", sa.String(), sa.ForeignKey("timesheets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("hours", sa.Float(), nullable=False, server_default="0"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("billable", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ts_entries_timesheet_idx", "timesheet_entries", ["timesheet_id"])
    op.create_index("ts_entries_project_date_idx", "timesheet_entries", ["project_id", "date"])
    op.create_index("ts_entries_unique", "timesheet_entries", ["timesheet_id", "project_id", "date"], unique=True)
    op.create_index("ts_entries_custom_fields_gin_idx", "timesheet_entries", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "timesheet_steps",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("timesheet_id", sa.String(), sa.ForeignKey("timesheets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("diff", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("snapshot", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ts_steps_timesheet_idx", "timesheet_steps", ["timesheet_id"])
    op.create_index("ts_steps_step_idx", "timesheet_steps", ["step"])


def downgrade() -> None:
    op.drop_index("ts_steps_step_idx", table_name="timesheet_steps")
    op.drop_index("ts_steps_timesheet_idx", table_name="timesheet_steps")
    op.drop_table("timesheet_steps")
    for idx in (
        "ts_entries_custom_fields_gin_idx", "ts_entries_unique",
        "ts_entries_project_date_idx", "ts_entries_timesheet_idx",
    ):
        op.drop_index(idx, table_name="timesheet_entries")
    op.drop_table("timesheet_entries")
    for idx in (
        "timesheets_custom_fields_gin_idx", "timesheets_approver_idx",
        "timesheets_status_idx", "timesheets_user_period_uniq",
    ):
        op.drop_index(idx, table_name="timesheets")
    op.drop_table("timesheets")
    op.drop_index("project_members_user_idx", table_name="project_members")
    op.drop_index("project_members_proj_user_uniq", table_name="project_members")
    op.drop_table("project_members")
    for idx in (
        "projects_custom_fields_gin_idx", "projects_client_idx",
        "projects_status_idx", "projects_code_idx",
    ):
        op.drop_index(idx, table_name="projects")
    op.drop_table("projects")
