"""ATS smoothing: interview format/meeting, candidate talent_pool, JD priority/handler/dept/published

Revision ID: 0049_ats_smoothing
Revises: 0048_interview_pipeline
Create Date: 2026-06-08

- interviews: format, location, meeting_id (FK meetings SET NULL) + index
- candidates: talent_pool (bool) + index
- job_descriptions: department, priority, handler_user_id (FK users SET NULL),
  published_at + indexes
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0049_ats_smoothing"
down_revision: Union[str, None] = "0048_interview_pipeline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Interviews
    op.add_column("interviews", sa.Column("format", sa.String(), nullable=True))
    op.add_column("interviews", sa.Column("location", sa.String(), nullable=True))
    op.add_column(
        "interviews",
        sa.Column("meeting_id", sa.String(),
                  sa.ForeignKey("meetings.id", ondelete="SET NULL"), nullable=True),
    )

    # Candidates
    op.add_column(
        "candidates",
        sa.Column("talent_pool", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.create_index("candidates_talent_pool_idx", "candidates", ["talent_pool"])

    # Job descriptions
    op.add_column("job_descriptions", sa.Column("department", sa.String(), nullable=True))
    op.add_column("job_descriptions", sa.Column("priority", sa.String(), nullable=True))
    op.add_column(
        "job_descriptions",
        sa.Column("handler_user_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("job_descriptions", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("jds_handler_idx", "job_descriptions", ["handler_user_id"])
    op.create_index("jds_priority_idx", "job_descriptions", ["priority"])


def downgrade() -> None:
    op.drop_index("jds_priority_idx", table_name="job_descriptions")
    op.drop_index("jds_handler_idx", table_name="job_descriptions")
    op.drop_column("job_descriptions", "published_at")
    op.drop_column("job_descriptions", "handler_user_id")
    op.drop_column("job_descriptions", "priority")
    op.drop_column("job_descriptions", "department")

    op.drop_index("candidates_talent_pool_idx", table_name="candidates")
    op.drop_column("candidates", "talent_pool")

    op.drop_column("interviews", "meeting_id")
    op.drop_column("interviews", "location")
    op.drop_column("interviews", "format")
