"""Lead team cleanup (2026-08-31) — no-op.

Originally a one-off data fix for a single deployment's lead team. Kept as an
empty revision so the migration chain stays intact.
"""

revision = "0121_lead_team_cleanup"
down_revision = "0120_bd_team_and_convert"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
