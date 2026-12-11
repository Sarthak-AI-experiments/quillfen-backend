import uuid
from sqlalchemy import Column, String, BigInteger, DateTime, ForeignKey, Index
from sqlalchemy.sql import func

from app.database import Base


class MessageAttachment(Base):
    """File attached to an email (inbound or outbound). Stored in S3."""
    __tablename__ = "message_attachments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    message_id = Column(String, ForeignKey("messages.id", ondelete="CASCADE"), nullable=False)
    name = Column(String, nullable=False)
    content_type = Column(String, nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    s3_key = Column(String, nullable=False)
    gmail_attachment_id = Column(String, nullable=True)  # for inbound (lazy fetch)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("message_attachments_message_idx", "message_id"),
    )
