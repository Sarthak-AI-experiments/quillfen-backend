"""dept_posts — Resource-Management department wall (Team Space)

Revision ID: 0061_dept_wall
Revises: 0060_outreach_hub
Create Date: 2026-06-17
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0061_dept_wall"
down_revision: Union[str, None] = "0060_outreach_hub"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dept_posts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("author_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("department", sa.String(), nullable=True),
        sa.Column("body", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("dept_posts_dept_created_idx", "dept_posts", ["department", "created_at"])


def downgrade() -> None:
    op.drop_index("dept_posts_dept_created_idx", table_name="dept_posts")
    op.drop_table("dept_posts")
