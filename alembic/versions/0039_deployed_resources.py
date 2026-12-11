"""client_holidays + resource_feedback

Revision ID: 0039_deployed_resources
Revises: 0038_mock_interviews
Create Date: 2026-05-22

- client_holidays: per-client (or per-resource override) holiday dates so ops
  knows when the client doesn't expect work.
- resource_feedback: deployed resources post their own weekly feedback /
  challenges. Reviewed by ops; visible to ops + admin. Hidden from clients.
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0039_deployed_resources"
down_revision: Union[str, None] = "0038_mock_interviews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Client-specific holiday calendar. Lives on the company (client).
    # Optional user_id for per-resource overrides (e.g. resource works for a
    # client whose org-wide holidays don't apply to them).
    op.create_table(
        "client_holidays",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "company_id", sa.String(),
            sa.ForeignKey("companies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id", sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,  # null = applies to all resources working for this client
        ),
        sa.Column("holiday_date", sa.Date(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "client_holidays_company_date_idx", "client_holidays",
        ["company_id", "holiday_date"],
    )
    op.create_index(
        "client_holidays_user_date_idx", "client_holidays",
        ["user_id", "holiday_date"],
    )

    # Free-form feedback from deployed resources. Severity guides ops triage.
    op.create_table(
        "resource_feedback",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=True),
        sa.Column(
            "category", sa.String(), nullable=False,
            server_default=sa.text("'other'"),
        ),
        # project | client | support | escalation | environment | other
        sa.Column(
            "severity", sa.String(), nullable=False,
            server_default=sa.text("'info'"),
        ),
        # info | warn | critical
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("ops_reviewer_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("ops_notes", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("resource_feedback_user_idx", "resource_feedback", ["user_id", "created_at"])
    op.create_index("resource_feedback_severity_idx", "resource_feedback", ["severity", "created_at"])
    op.create_index("resource_feedback_reviewed_idx", "resource_feedback", ["ops_reviewer_id", "reviewed_at"])


def downgrade() -> None:
    op.drop_index("resource_feedback_reviewed_idx", table_name="resource_feedback")
    op.drop_index("resource_feedback_severity_idx", table_name="resource_feedback")
    op.drop_index("resource_feedback_user_idx", table_name="resource_feedback")
    op.drop_table("resource_feedback")
    op.drop_index("client_holidays_user_date_idx", table_name="client_holidays")
    op.drop_index("client_holidays_company_date_idx", table_name="client_holidays")
    op.drop_table("client_holidays")
