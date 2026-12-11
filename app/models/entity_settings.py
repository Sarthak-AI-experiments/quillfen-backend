from sqlalchemy import Column, String, DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class EntitySettings(Base):
    """Singleton-per-entity-type row holding the custom_field_definitions JSONB array.

    `entity_type` is the PK so there is exactly one row per entity (lead, company, etc.).
    Field definitions are stored as a JSONB array on this row, keyed by uuid id.
    """
    __tablename__ = "entity_settings"

    entity_type = Column(String, primary_key=True)  # 'lead' | 'company' | 'candidate' | 'employee'
    custom_field_definitions = Column(JSONB, nullable=False, default=list, server_default="[]")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
