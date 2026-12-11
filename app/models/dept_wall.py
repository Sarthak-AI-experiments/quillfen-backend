import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base


class DeptPost(Base):
    """A message posted to the Resource-Management department wall (Team Space).

    Threaded, taggable feed. `department` optionally scopes a post to one
    department; null = visible on the org-wide wall. Engagement lives in the
    sibling tables: DeptPostTag (who's tagged), DeptPostAck (acknowledged),
    DeptPostComment (replies). `edited_at` is set when the author edits.
    """
    __tablename__ = "dept_posts"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    author_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    department = Column(String, nullable=True)
    body = Column(String, nullable=False)
    edited_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("dept_posts_dept_created_idx", "department", "created_at"),
    )


class DeptPostTag(Base):
    """A person tagged on a wall post (author tags them; they get notified)."""
    __tablename__ = "dept_post_tags"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    post_id = Column(String, ForeignKey("dept_posts.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("post_id", "user_id", name="dept_post_tags_post_user_uniq"),
        Index("dept_post_tags_post_idx", "post_id"),
        Index("dept_post_tags_user_idx", "user_id"),
    )


class DeptPostAck(Base):
    """A per-user acknowledgement of a wall post."""
    __tablename__ = "dept_post_acks"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    post_id = Column(String, ForeignKey("dept_posts.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("post_id", "user_id", name="dept_post_acks_post_user_uniq"),
        Index("dept_post_acks_post_idx", "post_id"),
    )


class DeptPostComment(Base):
    """A threaded comment/reply on a wall post."""
    __tablename__ = "dept_post_comments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    post_id = Column(String, ForeignKey("dept_posts.id", ondelete="CASCADE"), nullable=False)
    author_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("dept_post_comments_post_idx", "post_id", "created_at"),
    )
