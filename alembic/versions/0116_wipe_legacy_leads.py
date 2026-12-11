"""Wipe the legacy lead-generation data.

The old flow (state-machined leads, pipeline, conversions) was never adopted —
the team ran in Excel, and the living sheet (bd_leads) replaces it. The product owner
asked for the old data to be cleaned up so nobody confuses two lead lists.

Data only: the tables and routers stay for now (empty and harmless), so
nothing referencing the schema breaks. Cascades take the children —
sequence enrollments, cadence steps, and conversions, which existed only as
outgrowths of these leads. Activity audit rows for leads are removed too.
Schema demolition can follow once the sheet has survived its adoption test.
"""
from alembic import op

revision = "0116_wipe_legacy_leads"
down_revision = "0115_bd_leads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM activities WHERE entity_type = 'lead'")
    op.execute("DELETE FROM leads")   # conversions/enrollments/cadences cascade


def downgrade() -> None:
    pass  # deleted data is gone; the wipe was the point
