"""API keys for the partner API (/api/v1).

A key belongs to an integration, not a person: LEJC's backend holds one and
schedules practice calls with it. The key is stored hashed (sha256) and shown
exactly once, at creation. `scopes` is a list of "sessions:write",
"sessions:read", "reports:read"; an empty list grants nothing.
"""
import uuid
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base

SCOPES = ("sessions:write", "sessions:read", "reports:read")


class ApiKey(Base):
    __tablename__ = "api_keys"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    key_prefix = Column(String, nullable=False)
    key_hash = Column(String, nullable=False, unique=True)
    scopes = Column(JSONB, nullable=False, default=list, server_default="[]")
    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)


class ApiIdempotency(Base):
    """One stored response per (key, Idempotency-Key) so a retried create
    returns the first answer instead of a second session."""
    __tablename__ = "api_idempotency"

    api_key_id = Column(String, ForeignKey("api_keys.id", ondelete="CASCADE"), primary_key=True)
    idem_key = Column(String, primary_key=True)
    request_hash = Column(String, nullable=False)
    status_code = Column(Integer, nullable=False)
    body = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
