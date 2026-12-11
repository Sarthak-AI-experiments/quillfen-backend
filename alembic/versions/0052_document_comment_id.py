"""document.comment_id — per-message thread attachments

Revision ID: 0052_document_comment_id
Revises: 0051_interview_dual_subject
Create Date: 2026-06-09

Lets a document be an attachment on a specific comment (interview/JD threads).
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0052_document_comment_id"
down_revision: Union[str, None] = "0051_interview_dual_subject"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("comment_id", sa.String(),
                  sa.ForeignKey("comments.id", ondelete="CASCADE"), nullable=True),
    )
    op.create_index("documents_comment_idx", "documents", ["comment_id"])


def downgrade() -> None:
    op.drop_index("documents_comment_idx", table_name="documents")
    op.drop_column("documents", "comment_id")
