"""Vendor self-registration, and document types for the files it collects.

vendor_registrations holds the invite token, the form payload and the review
state. documents.doc_type gains the types the lead file and the registration
file actually store — the old check only knew the agreement paperwork.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0137_vendor_registrations"
down_revision = "0136_scrub_client_from_shares"
branch_labels = None
depends_on = None

_OLD = "doc_type IS NULL OR doc_type IN ('proposal','sow','profile_pack','agreement','nda','msa')"
_NEW = ("doc_type IS NULL OR doc_type IN ('proposal','sow','profile_pack','agreement','nda','msa',"
        "'deck','rfp','call_notes','other','gst','pan','msme','company_profile','cancelled_cheque')")


def upgrade() -> None:
    op.create_table(
        "vendor_registrations",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="invited"),
        sa.Column("token_hash", sa.String(64), nullable=True, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("contact_email", sa.String(200), nullable=False),
        sa.Column("contact_name", sa.String(200), nullable=True),
        sa.Column("company_hint", sa.String(200), nullable=True),
        sa.Column("invite_note", sa.Text(), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("invited_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reviewed_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("company_id", sa.String(), sa.ForeignKey("companies.id", ondelete="SET NULL"), nullable=True),
        sa.Column("invited_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_saved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("vendor_registrations_status_idx", "vendor_registrations", ["status"])
    op.create_index("vendor_registrations_email_idx", "vendor_registrations", ["contact_email"])
    op.drop_constraint("documents_doc_type_check", "documents", type_="check")
    op.create_check_constraint("documents_doc_type_check", "documents", _NEW)


def downgrade() -> None:
    op.drop_constraint("documents_doc_type_check", "documents", type_="check")
    op.execute("UPDATE documents SET doc_type = NULL WHERE doc_type NOT IN ('proposal','sow','profile_pack','agreement','nda','msa')")
    op.create_check_constraint("documents_doc_type_check", "documents", _OLD)
    op.drop_index("vendor_registrations_email_idx", table_name="vendor_registrations")
    op.drop_index("vendor_registrations_status_idx", table_name="vendor_registrations")
    op.drop_table("vendor_registrations")
