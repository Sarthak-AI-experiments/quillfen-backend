"""comment.subject_candidate_id — tag a JD discussion post to a specific candidate

Lets a JD-thread post (question/feedback/note) be scoped to the candidate it's
about, so threads with multiple profiles stay legible. Null = general post.

Revision ID: 0063_comment_subject_candidate
Revises: 0062_pipeline_documents
Create Date: 2026-06-17
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0063_comment_subject_candidate"
down_revision: Union[str, None] = "0062_pipeline_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "comments",
        sa.Column("subject_candidate_id", sa.String(), nullable=True),
    )
    op.create_foreign_key(
        "comments_subject_candidate_fk", "comments", "candidates",
        ["subject_candidate_id"], ["id"], ondelete="SET NULL",
    )
    op.create_index(
        "comments_subject_idx", "comments",
        ["entity_type", "entity_id", "subject_candidate_id"],
    )


def downgrade() -> None:
    op.drop_index("comments_subject_idx", table_name="comments")
    op.drop_constraint("comments_subject_candidate_fk", "comments", type_="foreignkey")
    op.drop_column("comments", "subject_candidate_id")
