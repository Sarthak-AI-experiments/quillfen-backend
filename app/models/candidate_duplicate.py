"""'Not the same person' — a sticky dismissal for a candidate pair.

Real people share names, and a warning that reappears forever trains the team
to click through it. Dismissals are stored once per unordered pair.
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, UniqueConstraint, func

from app.database import Base


class CandidateDuplicateDismissal(Base):
    __tablename__ = "candidate_duplicate_dismissals"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    # Always stored lower-id-first (see pair_key) so one dismissal covers both
    # directions of the pair.
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False)
    other_candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False)
    dismissed_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("candidate_id", "other_candidate_id", name="cand_dup_dismissal_pair_uniq"),
        Index("cand_dup_dismissal_candidate_idx", "candidate_id"),
    )


def pair_key(a: str, b: str) -> tuple[str, str]:
    """Order a candidate pair so it has one canonical representation."""
    return (a, b) if a <= b else (b, a)
