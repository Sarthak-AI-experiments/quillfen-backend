"""user manager_id

Revision ID: 0009_user_manager
Revises: 0008_notifications
Create Date: 2026-05-01
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0009_user_manager"
down_revision: Union[str, None] = "0008_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("manager_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.create_index("users_manager_id_idx", "users", ["manager_id"])


def downgrade() -> None:
    op.drop_index("users_manager_id_idx", table_name="users")
    op.drop_column("users", "manager_id")
