"""bd_leads.notes — the working-notes page behind a lead (the drawer's Notes tab).

Remarks stay one-line stamps on the sheet; this is the longer page behind
them, visible to whoever can see the lead (owner, managers, shared colleagues).
Documents on leads reuse the documents table with entity_type 'bd_lead'.
"""
from alembic import op
import sqlalchemy as sa

revision = "0135_bd_lead_notes"
down_revision = "0134_bd_lead_shares"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bd_leads", sa.Column("notes", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("bd_leads", "notes")
