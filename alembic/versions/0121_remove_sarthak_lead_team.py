"""Remove Sarthak from the lead team (Satish, 2026-08-31).

Two steps, because a tab survives as long as its person owns leads (by
design — removal must never hide data): drop the membership, and move the
SAMPLE rows that fell to him as the seeding fallback over to Satish. Real
leads are deliberately not touched — if he owns any, his tab stays until
they're reassigned in the UI.
"""
from alembic import op

revision = "0121_remove_sarthak_lead_team"
down_revision = "0120_bd_team_and_convert"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DELETE FROM bd_team_members
         WHERE user_id IN (SELECT id FROM users WHERE lower(name) LIKE 'sarthak%')
    """)
    op.execute("""
        UPDATE bd_leads
           SET owner_id = (SELECT id FROM users
                            WHERE active AND lower(name) LIKE 'satish%'
                            ORDER BY created_at LIMIT 1)
         WHERE id LIKE 'sample-bd-lead-%'
           AND owner_id IN (SELECT id FROM users WHERE lower(name) LIKE 'sarthak%')
           AND EXISTS (SELECT 1 FROM users WHERE active AND lower(name) LIKE 'satish%')
    """)


def downgrade() -> None:
    pass  # a people decision, not a schema one
