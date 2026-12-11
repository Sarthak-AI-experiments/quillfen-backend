"""Purge empty bd_leads rows.

'+ Row' used to create the row server-side immediately, so an abandoned click
left a blank lead behind. The button now drafts locally and saves only on the
first typed value; this clears the blanks the old behaviour already left.
"""
from alembic import op

revision = "0122_purge_empty_bd_rows"
down_revision = "0121_remove_sarthak_lead_team"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DELETE FROM bd_leads
         WHERE deleted_at IS NULL
           AND converted_company_id IS NULL
           AND COALESCE(name, '') = '' AND COALESCE(company, '') = ''
           AND COALESCE(email, '') = '' AND COALESCE(phone, '') = ''
           AND COALESCE(linkedin_url, '') = '' AND COALESCE(remarks, '') = ''
           AND call_status IS NULL AND email_status IS NULL
           AND linkedin_status IS NULL AND whatsapp_status IS NULL
    """)


def downgrade() -> None:
    pass
