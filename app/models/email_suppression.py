import uuid

from sqlalchemy import Column, String, Text, DateTime
from sqlalchemy.sql import func

from app.database import Base


class EmailSuppression(Base):
    """Addresses we must not email again — permanent bounces, complaints, or
    manual entries. The outbox drain marks rows to these addresses
    `suppressed` instead of retrying dead mailboxes (protects SES reputation)."""
    __tablename__ = "email_suppressions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    email = Column(String, nullable=False, unique=True)
    reason = Column(String, nullable=False)  # bounce | complaint | manual
    detail = Column(Text, nullable=True)     # e.g. the SES diagnostic code
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
