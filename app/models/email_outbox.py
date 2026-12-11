import uuid

from sqlalchemy import Boolean, Column, String, Text, DateTime, Integer, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class EmailOutbox(Base):
    """Transactional-email outbox. Every send becomes a row first; a Celery
    beat task drains pending rows with retry/backoff. The table doubles as the
    audit log of everything the system has ever (tried to) email."""
    __tablename__ = "email_outbox"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    kind = Column(String, nullable=False)                  # notification kind, e.g. timesheet_returned
    recipient = Column(String, nullable=False)             # email address
    recipient_user_id = Column(String, nullable=True)      # user id when known (BD copies have none)
    subject = Column(String, nullable=False)
    html_body = Column(Text, nullable=False)
    text_body = Column(Text, nullable=True)
    reply_to = Column(String, nullable=True)
    cc = Column(String, nullable=True)                     # comma-separated; the bd@ copy on outreach
    # internal | vendor | candidate | system — decided at queue time, used by
    # the drain to add List-Unsubscribe to external mail only.
    # Per-send From override — outreach goes out as the BD's name via the
    # product identity; NULL keeps the product default.
    from_name = Column(String, nullable=True)
    from_email = Column(String, nullable=True)
    audience = Column(String, nullable=False, default="internal", server_default="internal")
    # [{name, s3_key, content_type}] — a reference, not bytes: the file is
    # already durable in S3, and inlining it would bloat a retried row.
    attachments = Column(JSONB, nullable=True)
    # pending | sent | failed | skipped (kill switch / allowlist) | suppressed (bounces; phase 4)
    status = Column(String, nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    ses_message_id = Column(String, nullable=True)
    # Deterministic key to make retries / double-emits idempotent. Nullable —
    # only set where the emitter wants dedupe (e.g. day-scoped reminders).
    dedupe_key = Column(String, nullable=True, unique=True)
    # Held for the recipient's daily-digest preference; the drain coalesces
    # all of a user's due digest rows into one morning email.
    is_digest = Column(Boolean, nullable=False, default=False, server_default="false")
    entity_type = Column(String, nullable=True)
    entity_id = Column(String, nullable=True)
    scheduled_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    sent_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("email_outbox_drain_idx", "status", "scheduled_at"),
        Index("email_outbox_entity_idx", "entity_type", "entity_id"),
    )
