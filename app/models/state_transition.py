import uuid
from sqlalchemy import Column, String, DateTime, ForeignKey, Index
from sqlalchemy.sql import func

from app.database import Base


class StateTransition(Base):
    """Immutable log of every permitted state-machine transition on a lead or
    opportunity. The audit spine the dashboards (M7) compute from. Append-only
    — never updated or deleted.
    """
    __tablename__ = "state_transitions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    entity_type = Column(String, nullable=False)  # 'lead' | 'opportunity'
    entity_id = Column(String, nullable=False)
    from_state = Column(String, nullable=True)    # null on creation
    to_state = Column(String, nullable=False)
    user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reason = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("state_transitions_entity_idx", "entity_type", "entity_id", "created_at"),
        Index("state_transitions_to_state_idx", "to_state", "created_at"),
        Index("state_transitions_user_idx", "user_id", "created_at"),
    )
