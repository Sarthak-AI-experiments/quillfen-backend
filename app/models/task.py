import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Task(Base):
    __tablename__ = "tasks"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))

    # Polymorphic link — nullable for standalone tasks.
    entity_type = Column(String, nullable=True)  # 'lead'|'company'|'candidate'
    entity_id = Column(String, nullable=True)

    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    status = Column(String, nullable=False, default="todo")  # todo|in_progress|blocked|done|cancelled
    priority = Column(String, nullable=False, default="normal")  # low|normal|high|urgent
    due_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    assignee_id = Column(String, ForeignKey("users.id"), nullable=True)
    originator_id = Column(String, ForeignKey("users.id"), nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("tasks_entity_idx", "entity_type", "entity_id"),
        Index("tasks_assignee_idx", "assignee_id"),
        Index("tasks_status_idx", "status"),
        Index("tasks_due_at_idx", "due_at"),
        Index("tasks_priority_idx", "priority"),
        Index("tasks_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )
