import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index
from sqlalchemy.sql import func

from app.database import Base


class Comment(Base):
    """Polymorphic comment thread, shared by leads and tasks today.

    Soft-deletes (deleted_at) so audit trails survive. Edits are in-place;
    we don't keep history yet — add a separate revisions table if that
    becomes a requirement.
    """
    __tablename__ = "comments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    entity_type = Column(String, nullable=False)  # 'lead' | 'task'
    entity_id = Column(String, nullable=False)
    author_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    body = Column(Text, nullable=False)
    # Post type for entity threads: 'note' (default) | 'question' | 'feedback'.
    kind = Column(String, nullable=False, default="note", server_default="note")
    # Optional: scope a JD-thread post to the specific candidate ("profile") the
    # question/feedback is about. Null = general / whole-entity post.
    subject_candidate_id = Column(
        String, ForeignKey("candidates.id", ondelete="SET NULL"), nullable=True,
    )

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("comments_entity_idx", "entity_type", "entity_id", "created_at"),
        Index("comments_author_idx", "author_id", "created_at"),
        Index("comments_subject_idx", "entity_type", "entity_id", "subject_candidate_id"),
    )
