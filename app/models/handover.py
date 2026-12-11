import uuid
from sqlalchemy import Column, String, Text, Date, DateTime, ForeignKey, Index, CheckConstraint, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base


class HandoverChecklist(Base):
    """Generated when an opportunity reaches CLOSED_WON (AUT-10). Captures the
    requirement summary, agreed terms and onboarding date for delivery handover.
    One per opportunity.
    """
    __tablename__ = "handover_checklists"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    opportunity_id = Column(String, ForeignKey("conversions.id", ondelete="CASCADE"), nullable=False)
    requirement_summary = Column(Text, nullable=True)
    agreed_terms = Column(Text, nullable=True)
    onboarding_date = Column(Date, nullable=True)
    status = Column(String, nullable=False, default="open")  # open|in_progress|done
    notes = Column(Text, nullable=True)
    created_by = Column(String, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("opportunity_id", name="handover_checklists_opp_uniq"),
        Index("handover_checklists_opp_idx", "opportunity_id"),
    )


class ProfilePackItem(Base):
    """A candidate profile sent to a client on an opportunity. Tracks send time,
    per-profile client feedback, and supports the 24–48h profile-submission SLA
    measured from the discovery meeting.
    """
    __tablename__ = "profile_pack_items"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    opportunity_id = Column(String, ForeignKey("conversions.id", ondelete="CASCADE"), nullable=False)
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="SET NULL"), nullable=True)
    candidate_name = Column(String, nullable=True)
    status = Column(String, nullable=False, default="sent")  # sent|shortlisted|rejected|interview|feedback_pending
    sent_at = Column(DateTime(timezone=True), nullable=True)
    discovery_meeting_at = Column(DateTime(timezone=True), nullable=True)
    client_feedback = Column(Text, nullable=True)
    feedback_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "status IN ('sent','shortlisted','rejected','interview','feedback_pending')",
            name="profile_pack_items_status_check",
        ),
        Index("profile_pack_items_opp_idx", "opportunity_id"),
        Index("profile_pack_items_candidate_idx", "candidate_id"),
    )
