"""comments table (polymorphic, leads + tasks)

Revision ID: 0035_comments
Revises: 0034_user_secondary_manager
Create Date: 2026-05-22
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0035_comments"
down_revision: Union[str, None] = "0034_user_secondary_manager"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "comments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("entity_type", sa.String(), nullable=False),  # 'lead' | 'task'
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("author_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "comments_entity_idx", "comments",
        ["entity_type", "entity_id", "created_at"],
    )
    op.create_index("comments_author_idx", "comments", ["author_id", "created_at"])


def downgrade() -> None:
    op.drop_index("comments_author_idx", table_name="comments")
    op.drop_index("comments_entity_idx", table_name="comments")
    op.drop_table("comments")
