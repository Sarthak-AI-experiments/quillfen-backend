"""user secondary_manager_id

Revision ID: 0034_user_secondary_manager
Revises: 0033_meeting_meet_link
Create Date: 2026-05-22
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0034_user_secondary_manager"
down_revision: Union[str, None] = "0033_meeting_meet_link"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("secondary_manager_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.create_index("users_secondary_manager_id_idx", "users", ["secondary_manager_id"])


def downgrade() -> None:
    op.drop_index("users_secondary_manager_id_idx", table_name="users")
    op.drop_column("users", "secondary_manager_id")
