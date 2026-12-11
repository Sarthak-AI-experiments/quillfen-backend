"""Tokens that let someone act by replying to an email.

The credential rides in the RECIPIENT address (`note-{token}@reply.…`), never
in the sender, because the sender is not trustworthy: people reply-all, forward
the thread to a colleague, and `From:` is trivially forged. Whoever holds the
token holds the authority the token names — the same model as a magic link.

Why a table and not a signed JWT: an email local-part is capped at 64
characters (RFC 5321) and a JWT for this payload is ~256. A short opaque token
with the hash at rest is the only shape that fits in an address, and it buys
revocation and single-use for free, which a stateless token cannot give.

`actor_id` is what makes this usable beyond the vendor case. The vendor tokens
deliberately identify only a share — any human holding the link may answer.
An internal action ("write MY note", "comment AS me") asserts an identity, so
the token names the actor and the handler re-checks their authority against
the live record at use time. A token can never act for someone who lost the
right in the meantime.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, UniqueConstraint

from app.database import Base


class InboundToken(Base):
    __tablename__ = "inbound_tokens"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))

    # What replying to this address does. Also the address prefix, so the
    # router can dispatch without a database lookup on unknown mail.
    purpose = Column(String, nullable=False)

    # sha256 of the raw token. The raw value exists only in the email address.
    token_hash = Column(String, nullable=False)

    # What the reply acts on, and who it acts as.
    entity_type = Column(String, nullable=False)
    entity_id = Column(String, nullable=False)
    actor_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=True)

    # Free-form extras a handler needs and cannot re-derive — e.g. which day a
    # timesheet nudge was for, so a late reply files against the right date
    # rather than today.
    context = Column(String, nullable=True)  # JSON blob, handler-defined

    expires_at = Column(DateTime(timezone=True), nullable=True)
    # Set on first successful use when the purpose is single-use. Replies that
    # arrive twice (a vendor's client re-sending) must not act twice.
    used_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        UniqueConstraint("token_hash", name="inbound_tokens_token_key"),
        Index("inbound_tokens_purpose_idx", "purpose"),
        Index("inbound_tokens_entity_idx", "entity_type", "entity_id"),
    )
