"""users.notification_prefs JSONB column for per-user, per-kind in-app/email opt-out.

Revision ID: 0024_user_notification_prefs
Revises: 0023_leave_role_to_profile
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0024_user_notification_prefs"
down_revision: Union[str, None] = "0023_leave_role_to_profile"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "notification_prefs",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "notification_prefs")
