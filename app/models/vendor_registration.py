"""A vendor filling in their own profile from an invite link.

Nothing here is a vendor yet: the row is the form and its state. Approve
creates the Company, its contacts and re-homes the documents; the registration
keeps pointing at what it became.
"""
import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB

from app.database import Base


STATUSES = ("invited", "submitted", "changes_requested", "approved", "declined", "withdrawn")


class VendorRegistration(Base):
    __tablename__ = "vendor_registrations"
    __table_args__ = (
        Index("vendor_registrations_status_idx", "status"),
        Index("vendor_registrations_email_idx", "contact_email"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    status = Column(String(24), nullable=False, default="invited", server_default="invited")
    token_hash = Column(String(64), nullable=True, unique=True)   # None once approved/declined/withdrawn
    expires_at = Column(DateTime(timezone=True), nullable=True)

    contact_email = Column(String(200), nullable=False)
    contact_name = Column(String(200), nullable=True)
    company_hint = Column(String(200), nullable=True)          # what we called them in the invite
    invite_note = Column(Text, nullable=True)                  # the inviter's line, shown atop the form

    payload = Column(JSONB, nullable=False, default=dict, server_default="{}")
    review_note = Column(Text, nullable=True)                  # last "ask for changes" / decline reason

    invited_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    company_id = Column(String, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)

    invited_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_saved_at = Column(DateTime(timezone=True), nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
