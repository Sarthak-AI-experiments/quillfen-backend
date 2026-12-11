import uuid

from sqlalchemy import Column, String, Boolean, Integer, DateTime, ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class NotificationKindSettings(Base):
    """Org-level overrides for one notification kind. A row exists only when
    an admin customized something; NULL columns mean "registry default".
    Deleting the row is "reset to default"."""
    __tablename__ = "notification_kind_settings"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    kind = Column(String, nullable=False, unique=True)
    enabled = Column(Boolean, nullable=True)          # org master switch for the kind
    in_app_enabled = Column(Boolean, nullable=True)
    email_enabled = Column(Boolean, nullable=True)
    parties = Column(JSONB, nullable=True)            # list[str] — replaces default parties
    batch_minutes = Column(Integer, nullable=True)
    escalate_after_hours = Column(Integer, nullable=True)
    renudge_hours = Column(Integer, nullable=True)
    updated_by_id = Column(String, nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class EmailTemplateOverride(Base):
    """Admin-edited copy for one kind's email. NULL fields fall back to the
    registry default; deleting the row restores everything."""
    __tablename__ = "email_template_overrides"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    kind = Column(String, nullable=False, unique=True)
    subject_tmpl = Column(String, nullable=True)
    heading_tmpl = Column(String, nullable=True)
    lead_tmpl = Column(String, nullable=True)
    note_label = Column(String, nullable=True)
    cta_label = Column(String, nullable=True)
    updated_by_id = Column(String, nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class EmailTemplateVersion(Base):
    """A superseded version of one kind's template.

    Written whenever an override is replaced or reset, so "I preferred what it
    said before" is recoverable. Append-only; the current text lives in
    EmailTemplateOverride.
    """
    __tablename__ = "email_template_versions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    kind = Column(String, nullable=False)
    subject_tmpl = Column(String, nullable=True)
    heading_tmpl = Column(String, nullable=True)
    lead_tmpl = Column(String, nullable=True)
    note_label = Column(String, nullable=True)
    cta_label = Column(String, nullable=True)
    saved_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("email_tmpl_versions_kind_idx", "kind", "created_at"),
    )
