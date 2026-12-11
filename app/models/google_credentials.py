from sqlalchemy import Column, String, DateTime, ForeignKey, BigInteger
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class GoogleCredentials(Base):
    """Per-user Google OAuth credentials. Refresh token is encrypted at rest."""
    __tablename__ = "google_credentials"

    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    email = Column(String, nullable=False)  # the connected Google account
    refresh_token_encrypted = Column(String, nullable=False)
    access_token = Column(String, nullable=True)
    access_token_expires_at = Column(DateTime(timezone=True), nullable=True)
    scopes = Column(JSONB, nullable=False, default=list, server_default="[]")

    # Gmail watch state
    gmail_history_id = Column(String, nullable=True)
    gmail_watch_expires_at = Column(DateTime(timezone=True), nullable=True)

    # Calendar sync state
    calendar_sync_token = Column(String, nullable=True)
    calendar_channel_id = Column(String, nullable=True)
    calendar_resource_id = Column(String, nullable=True)
    calendar_watch_expires_at = Column(DateTime(timezone=True), nullable=True)

    connected_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
