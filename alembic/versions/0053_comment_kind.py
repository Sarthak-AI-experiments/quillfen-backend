"""comment.kind — post type (note/question/feedback) for entity threads

Revision ID: 0053_comment_kind
Revises: 0052_document_comment_id
Create Date: 2026-06-15
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0053_comment_kind"
down_revision: Union[str, None] = "0052_document_comment_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "comments",
        sa.Column("kind", sa.String(), nullable=False, server_default="note"),
    )


def downgrade() -> None:
    op.drop_column("comments", "kind")
