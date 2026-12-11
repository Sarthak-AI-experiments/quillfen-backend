import uuid
from sqlalchemy import Column, String, BigInteger, Integer, DateTime, ForeignKey, Index, CheckConstraint, text
from sqlalchemy.sql import func

from app.database import Base


class Document(Base):
    __tablename__ = "documents"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    entity_type = Column(String, nullable=False)  # 'lead' | 'company' | 'candidate' | 'interview' | 'jd' | 'opportunity'
    entity_id = Column(String, nullable=False)
    # When set, this document is an attachment on a specific comment/thread message.
    comment_id = Column(String, ForeignKey("comments.id", ondelete="CASCADE"), nullable=True)

    name = Column(String, nullable=False)
    s3_key = Column(String, nullable=False, unique=True)
    content_type = Column(String, nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    # SHA-256 of the file bytes — a byte-identical resume arriving from two
    # vendors is a strong duplicate signal. NULL for pre-existing rows.
    content_sha256 = Column(String(64), nullable=True)

    # Sales document workflow (nullable; set for opportunity proposals/SOW/etc.).
    doc_type = Column(String, nullable=True)  # proposal|sow|profile_pack|agreement|nda|msa
    version = Column(Integer, nullable=False, default=1, server_default="1")
    status = Column(String, nullable=True)    # draft|sent|viewed|signed|declined
    sent_at = Column(DateTime(timezone=True), nullable=True)
    signed_at = Column(DateTime(timezone=True), nullable=True)

    uploaded_by = Column(String, ForeignKey("users.id"), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            "doc_type IS NULL OR doc_type IN "
            "('proposal','sow','profile_pack','agreement','nda','msa')",
            name="documents_doc_type_check",
        ),
        CheckConstraint(
            "status IS NULL OR status IN "
            "('draft','sent','viewed','signed','declined','pending_review','rejected')",
            name="documents_status_check",
        ),
        Index("documents_entity_idx", "entity_type", "entity_id"),
        Index("documents_uploaded_by_idx", "uploaded_by"),
        Index("documents_comment_idx", "comment_id"),
        Index("documents_content_sha256_idx", "content_sha256"),
        Index(
            "documents_opportunity_doc_idx", "entity_id", "doc_type", "version",
            postgresql_where=text("doc_type IS NOT NULL"),
        ),
    )
