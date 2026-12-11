import uuid
from sqlalchemy import Boolean, Column, String, Text, Integer, DateTime, ForeignKey, Index, CheckConstraint, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base

# Personalisation tokens supported in template bodies/subjects (M3).
TEMPLATE_TOKENS = ("first_name", "designation", "account", "opening_line")


class Template(Base):
    """Versioned outreach template (email or call script). Each logical template
    is a `family_id`; editing creates a new version. Approval (draft->approved)
    and structural edits are gated to BD_HEAD at the API layer.
    """
    __tablename__ = "templates"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    kind = Column(String, nullable=False, default="email")  # email|call_script
    version = Column(Integer, nullable=False, default=1)
    family_id = Column(String, nullable=False)
    status = Column(String, nullable=False, default="draft")  # draft|approved|archived
    subject = Column(Text, nullable=True)   # email only
    # Outreach: which Compose group the template sits in, and whether it needs
    # a personal line per recipient (the {{opener}} slot).
    stage = Column(String(24), nullable=False, default="cold", server_default="cold")  # cold|followup|warm|dormant
    requires_opener = Column(Boolean, nullable=False, default=False, server_default="false")
    body = Column(Text, nullable=False, default="")

    created_by = Column(String, ForeignKey("users.id"), nullable=True)
    approved_by = Column(String, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("kind IN ('email','call_script')", name="templates_kind_check"),
        CheckConstraint("status IN ('draft','approved','archived')", name="templates_status_check"),
        UniqueConstraint("family_id", "version", name="templates_family_version_uniq"),
        Index("templates_family_idx", "family_id"),
        Index("templates_status_idx", "status"),
    )
