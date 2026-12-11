"""Remove the sample leads — the lead-gen team is on the living sheet now.

0117 seeded ten rows with fixed 'sample-bd-lead-NN' ids and '(sample)' in the
name. Only rows that still carry BOTH markers go: a sample row somebody
overwrote with a real prospect (renamed) is real data and stays. Events and
outreach sends cascade with the lead.
"""
from alembic import op

revision = "0131_clear_sample_leads"
down_revision = "0130_theme_default_auto"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM bd_leads WHERE id LIKE 'sample-bd-lead-%' AND name LIKE '%(sample)%'"
    )


def downgrade() -> None:
    # Sample data is not restored — re-run 0117's seed if a demo needs it.
    pass
