import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, Boolean
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Meeting(Base):
    __tablename__ = "meetings"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    location = Column(String, nullable=True)

    start_at = Column(DateTime(timezone=True), nullable=False)
    end_at = Column(DateTime(timezone=True), nullable=False)

    status = Column(String, nullable=False, default="scheduled")  # scheduled|completed|cancelled

    organizer_id = Column(String, ForeignKey("users.id"), nullable=False)
    attendee_user_ids = Column(JSONB, nullable=True)   # list[str]
    attendee_emails = Column(JSONB, nullable=True)     # list[str]

    entity_type = Column(String, nullable=True)
    entity_id = Column(String, nullable=True)

    notes = Column(Text, nullable=True)

    # Calendar sync state — tracks the organizer's calendar event.
    gcal_event_id = Column(String, nullable=True)
    gcal_etag = Column(String, nullable=True)
    gcal_html_link = Column(String, nullable=True)
    meet_link = Column(String, nullable=True)
    # Synced in from Google but the organizer isn't a CRM user — read-only on our side.
    is_external = Column(Boolean, nullable=False, default=False, server_default="false")
    external_organizer_email = Column(String, nullable=True)

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("meetings_organizer_idx", "organizer_id"),
        Index("meetings_entity_idx", "entity_type", "entity_id"),
        Index("meetings_start_at_idx", "start_at"),
        Index("meetings_gcal_event_idx", "gcal_event_id"),
    )
