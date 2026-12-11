"""Auto is the default theme — dark 19:00–07:00 IST, light by day.

Phase 1 shipped with Light as the default and Dark labelled beta while pages
were swept. The sweep is done; anyone who never chose a theme now gets Auto.
Rows still on the old default flip too — Phase 1 was live for a few hours, so
'light' means 'never chose' for practically everyone; the few who picked Light
explicitly today pick it once more.
"""
from alembic import op
import sqlalchemy as sa

revision = "0130_theme_default_auto"
down_revision = "0129_user_theme_pref"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("users", "theme_pref", server_default="auto")
    op.execute(sa.text("UPDATE users SET theme_pref = 'auto' WHERE theme_pref = 'light'"))


def downgrade() -> None:
    op.alter_column("users", "theme_pref", server_default="light")
