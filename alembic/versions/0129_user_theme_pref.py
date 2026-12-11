"""users.theme_pref — light | dark | auto (auto = IST clock, dark 19:00–07:00).

A person's preference, not a browser's: stored server-side so it follows them
across devices, mirrored in localStorage on the client to avoid a white flash.
"""
from alembic import op
import sqlalchemy as sa

revision = "0129_user_theme_pref"
down_revision = "0128_user_last_seen"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("theme_pref", sa.String(8), nullable=False, server_default="light"))


def downgrade() -> None:
    op.drop_column("users", "theme_pref")
