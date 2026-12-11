"""projects.resource_manager_id + timesheet_feedback table

Revision ID: 0036_timesheet_feedback
Revises: 0035_comments
Create Date: 2026-05-22
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0036_timesheet_feedback"
down_revision: Union[str, None] = "0035_comments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Per-project resource manager (L2 reviewer for timesheets). Nullable so
    # existing projects keep working with no L2 review.
    op.add_column(
        "projects",
        sa.Column(
            "resource_manager_id", sa.String(),
            sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
        ),
    )
    op.create_index(
        "projects_resource_manager_idx", "projects", ["resource_manager_id"],
    )

    # One row per (timesheet, reviewer). Reviewers edit-in-place; no thread.
    op.create_table(
        "timesheet_feedback",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "timesheet_id", sa.String(),
            sa.ForeignKey("timesheets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "reviewer_id", sa.String(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        # 'line_manager' (user.manager_id or secondary_manager_id) or
        # 'resource_manager' (project.resource_manager_id). Stored for display
        # and so we know which role the reviewer wrote on behalf of.
        sa.Column("reviewer_role", sa.String(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "timesheet_feedback_ts_reviewer_uniq", "timesheet_feedback",
        ["timesheet_id", "reviewer_id"], unique=True,
    )
    op.create_index(
        "timesheet_feedback_reviewer_idx", "timesheet_feedback",
        ["reviewer_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("timesheet_feedback_reviewer_idx", table_name="timesheet_feedback")
    op.drop_index("timesheet_feedback_ts_reviewer_uniq", table_name="timesheet_feedback")
    op.drop_table("timesheet_feedback")
    op.drop_index("projects_resource_manager_idx", table_name="projects")
    op.drop_column("projects", "resource_manager_id")
