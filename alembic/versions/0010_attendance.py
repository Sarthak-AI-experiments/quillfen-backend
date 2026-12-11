"""attendance & leave management

Revision ID: 0010_attendance
Revises: 0009_user_manager
Create Date: 2026-05-04
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0010_attendance"
down_revision: Union[str, None] = "0009_user_manager"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "leave_types",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("code", sa.String(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("color", sa.String(), nullable=True),
        sa.Column("paid", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("kind", sa.String(), nullable=False, server_default="leave"),
        sa.Column("default_annual_quota", sa.Float(), nullable=False, server_default="0"),
        sa.Column("accrual", sa.String(), nullable=False, server_default="upfront"),
        sa.Column("carry_forward_cap", sa.Float(), nullable=False, server_default="0"),
        sa.Column("encashable", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("allow_half_day", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("allow_negative", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("requires_attachment_after_days", sa.Float(), nullable=True),
        sa.Column("min_days", sa.Float(), nullable=True),
        sa.Column("max_days", sa.Float(), nullable=True),
        sa.Column("notice_days", sa.Integer(), nullable=True),
        sa.Column("gender_restriction", sa.String(), nullable=True),
        sa.Column("role_restriction", sa.String(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("leave_types_code_idx", "leave_types", ["code"])
    op.create_index("leave_types_kind_idx", "leave_types", ["kind"])

    op.create_table(
        "leave_policies",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("leave_type_id", sa.String(), sa.ForeignKey("leave_types.id", ondelete="CASCADE"), nullable=False),
        sa.Column("l1_approver_kind", sa.String(), nullable=False, server_default="manager"),
        sa.Column("l1_approver_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("l1_approver_role", sa.String(), nullable=True),
        sa.Column("l2_required", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("l2_threshold_days", sa.Float(), nullable=True),
        sa.Column("l2_approver_kind", sa.String(), nullable=True),
        sa.Column("l2_approver_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("l2_approver_role", sa.String(), nullable=True),
        sa.Column("auto_approve", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("sla_hours", sa.Integer(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("leave_policies_type_idx", "leave_policies", ["leave_type_id"])

    op.create_table(
        "leave_balances",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("leave_type_id", sa.String(), sa.ForeignKey("leave_types.id", ondelete="CASCADE"), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("entitled", sa.Float(), nullable=False, server_default="0"),
        sa.Column("used", sa.Float(), nullable=False, server_default="0"),
        sa.Column("pending", sa.Float(), nullable=False, server_default="0"),
        sa.Column("carried_forward", sa.Float(), nullable=False, server_default="0"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("leave_balances_user_type_year_idx", "leave_balances", ["user_id", "leave_type_id", "year"], unique=True)

    op.create_table(
        "comp_off_credits",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("earned_for_date", sa.Date(), nullable=False),
        sa.Column("days", sa.Float(), nullable=False, server_default="1"),
        sa.Column("expires_on", sa.Date(), nullable=True),
        sa.Column("consumed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("approved_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("comp_off_user_idx", "comp_off_credits", ["user_id"])
    op.create_index("comp_off_consumed_idx", "comp_off_credits", ["consumed"])

    op.create_table(
        "leave_requests",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("leave_type_id", sa.String(), sa.ForeignKey("leave_types.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("half_day", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("half_day_slot", sa.String(), nullable=True),
        sa.Column("total_days", sa.Float(), nullable=False, server_default="0"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("attachments", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("current_step", sa.String(), nullable=False, server_default="l1"),
        sa.Column("l1_approver_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("l2_approver_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("requires_l2", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("comp_off_credit_id", sa.String(), sa.ForeignKey("comp_off_credits.id", ondelete="SET NULL"), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("leave_requests_user_idx", "leave_requests", ["user_id"])
    op.create_index("leave_requests_type_idx", "leave_requests", ["leave_type_id"])
    op.create_index("leave_requests_status_idx", "leave_requests", ["status"])
    op.create_index("leave_requests_dates_idx", "leave_requests", ["start_date", "end_date"])
    op.create_index("leave_requests_l1_idx", "leave_requests", ["l1_approver_id"])
    op.create_index("leave_requests_l2_idx", "leave_requests", ["l2_approver_id"])
    op.create_index("leave_requests_custom_fields_gin_idx", "leave_requests", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "leave_request_steps",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("request_id", sa.String(), sa.ForeignKey("leave_requests.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("leave_request_steps_req_idx", "leave_request_steps", ["request_id"])
    op.create_index("leave_request_steps_step_idx", "leave_request_steps", ["step"])

    op.create_table(
        "holidays",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("optional", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("location", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("holidays_date_idx", "holidays", ["date"])


def downgrade() -> None:
    op.drop_index("holidays_date_idx", table_name="holidays")
    op.drop_table("holidays")
    op.drop_index("leave_request_steps_step_idx", table_name="leave_request_steps")
    op.drop_index("leave_request_steps_req_idx", table_name="leave_request_steps")
    op.drop_table("leave_request_steps")
    for idx in (
        "leave_requests_custom_fields_gin_idx",
        "leave_requests_l2_idx", "leave_requests_l1_idx",
        "leave_requests_dates_idx", "leave_requests_status_idx",
        "leave_requests_type_idx", "leave_requests_user_idx",
    ):
        op.drop_index(idx, table_name="leave_requests")
    op.drop_table("leave_requests")
    op.drop_index("comp_off_consumed_idx", table_name="comp_off_credits")
    op.drop_index("comp_off_user_idx", table_name="comp_off_credits")
    op.drop_table("comp_off_credits")
    op.drop_index("leave_balances_user_type_year_idx", table_name="leave_balances")
    op.drop_table("leave_balances")
    op.drop_index("leave_policies_type_idx", table_name="leave_policies")
    op.drop_table("leave_policies")
    op.drop_index("leave_types_kind_idx", table_name="leave_types")
    op.drop_index("leave_types_code_idx", table_name="leave_types")
    op.drop_table("leave_types")
