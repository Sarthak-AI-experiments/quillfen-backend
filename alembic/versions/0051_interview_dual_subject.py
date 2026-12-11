"""interview dual subject: candidate_id nullable + interviewee_user_id

Revision ID: 0051_interview_dual_subject
Revises: 0050_vendor_profile
Create Date: 2026-06-08

An interview can be of an external candidate OR an internal employee. Make
candidate_id nullable and add interviewee_user_id (FK users).
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0051_interview_dual_subject"
down_revision: Union[str, None] = "0050_vendor_profile"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("interviews", "candidate_id", existing_type=sa.String(), nullable=True)
    op.add_column(
        "interviews",
        sa.Column("interviewee_user_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
    )
    op.create_index("interviews_interviewee_user_idx", "interviews", ["interviewee_user_id"])


def downgrade() -> None:
    op.drop_index("interviews_interviewee_user_idx", table_name="interviews")
    op.drop_column("interviews", "interviewee_user_id")
    # Note: reverting candidate_id to NOT NULL would fail if employee-only
    # interviews exist; leave it nullable on downgrade.
