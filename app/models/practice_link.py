"""A shareable, no-email door onto a requirement's practice call.

One row = one link the admin circulates. Each person who opens it and fills
in name + phone (+ organisation) gets their own practice session, created on
the spot and stamped with `practice_link_id`, so uses are countable and the
link can be capped or switched off without touching sessions already made.
"""
import secrets
import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, func

from app.database import Base


def make_slug() -> str:
    # 12 url-safe chars ≈ 71 bits: unguessable, short enough for WhatsApp.
    return secrets.token_urlsafe(9)


class PracticeLink(Base):
    __tablename__ = "practice_links"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    slug = Column(String, nullable=False, unique=True, default=make_slug)
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="CASCADE"), nullable=False, index=True)
    label = Column(String, nullable=True)                 # "Batch 2 · Mumbai volunteers"
    language = Column(String, nullable=True)              # Hindi | Hinglish | English
    voice = Column(String, nullable=True)                 # arjun | kiara | matthew | tiffany
    max_duration_min = Column(Integer, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    expires_at = Column(DateTime(timezone=True), nullable=True)
    max_uses = Column(Integer, nullable=True)             # NULL = unlimited
    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
