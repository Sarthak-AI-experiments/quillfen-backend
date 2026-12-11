"""users.last_seen_at — who actually uses the application.

Touched by authenticated activity (throttled to one write per 15 minutes per
user, in get_current_user), not by login alone: sessions are long-lived, so
'last login' would flatter nobody-opened-it-for-weeks accounts.
"""
from alembic import op
import sqlalchemy as sa

revision = "0128_user_last_seen"
down_revision = "0127_bd_member_grant"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "last_seen_at")
