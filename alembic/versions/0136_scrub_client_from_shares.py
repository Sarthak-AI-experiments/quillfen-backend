"""Vendor shares never carry the client's name in the title.

The email subject and the portal heading are the snapshot title. Twelve
shares went out with 'AI Scientist - Persistent'. Strip the client name (and
its distinctive first word) from stored titles; descriptions are left to the
team, who may mention a client on purpose.
"""
from alembic import op
import sqlalchemy as sa

revision = "0136_scrub_client_from_shares"
down_revision = "0135_bd_lead_notes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from app.services.vendor_privacy import scrub_client
    conn = op.get_bind()
    rows = conn.execute(sa.text("""
        SELECT s.id, s.sent_title, co.name FROM jd_vendor_shares s
        JOIN job_descriptions j ON j.id = s.jd_id
        JOIN companies co ON co.id = j.client_company_id
        WHERE s.sent_title IS NOT NULL""")).fetchall()
    for sid, title, client in rows:
        clean = scrub_client(title, client)
        if clean != title:
            conn.execute(sa.text("UPDATE jd_vendor_shares SET sent_title = :t WHERE id = :id"), {"t": clean, "id": sid})


def downgrade() -> None:
    pass  # titles are not restored; the snapshot is what the vendor should have seen
