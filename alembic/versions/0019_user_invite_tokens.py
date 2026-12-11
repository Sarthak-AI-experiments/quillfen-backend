"""user_invite_tokens for emailing CRM-user invites with set-password links.

Revision ID: 0019_user_invite_tokens
Revises: 0018_run_cand_nullable
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0019_user_invite_tokens"
down_revision: Union[str, None] = "0018_run_cand_nullable"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_invite_tokens",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token", sa.String(), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("user_invite_tokens_token_idx", "user_invite_tokens", ["token"])
    op.create_index("user_invite_tokens_user_idx", "user_invite_tokens", ["user_id"])


def downgrade() -> None:
    op.drop_index("user_invite_tokens_token_idx", table_name="user_invite_tokens")
    op.drop_index("user_invite_tokens_user_idx", table_name="user_invite_tokens")
    op.drop_table("user_invite_tokens")
