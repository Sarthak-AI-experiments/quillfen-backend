import uuid
from sqlalchemy import Column, String, Integer, DateTime, ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class AuditExport(Base):
    """One row per bulk export (M8). Bulk export is BD_HEAD/ADMIN only and every
    export is logged here for audit."""
    __tablename__ = "audit_exports"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=True)
    entity = Column(String, nullable=False)   # leads|opportunities|companies|...
    fmt = Column(String, nullable=False, default="csv")
    row_count = Column(Integer, nullable=False, default=0)
    filters = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("audit_exports_user_idx", "user_id", "created_at"),
        Index("audit_exports_entity_idx", "entity", "created_at"),
    )
