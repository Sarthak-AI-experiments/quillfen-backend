import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, BigInteger
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Message(Base):
    """A Gmail message we've sent or received. Linked optionally to a CRM entity."""
    __tablename__ = "messages"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    gmail_message_id = Column(String, nullable=False, unique=True)
    gmail_thread_id = Column(String, nullable=True)

    direction = Column(String, nullable=False)  # 'outbound' | 'inbound'
    from_address = Column(String, nullable=True)
    to_addresses = Column(JSONB, nullable=True)
    cc_addresses = Column(JSONB, nullable=True)
    bcc_addresses = Column(JSONB, nullable=True)
    subject = Column(String, nullable=True)
    snippet = Column(String, nullable=True)
    body_text = Column(Text, nullable=True)
    body_html = Column(Text, nullable=True)

    entity_type = Column(String, nullable=True)  # 'lead' | 'company' | 'candidate'
    entity_id = Column(String, nullable=True)

    sent_at = Column(DateTime(timezone=True), nullable=True)
    received_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String, ForeignKey("users.id"), nullable=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=True)  # mailbox owner

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("messages_thread_idx", "gmail_thread_id"),
        Index("messages_entity_idx", "entity_type", "entity_id", "sent_at"),
        Index("messages_user_idx", "user_id"),
    )
