import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, Float
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Interview(Base):
    __tablename__ = "interviews"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    # An interview has exactly one subject: an external candidate OR an internal
    # employee (user). candidate_id is nullable so employees can be interviewed
    # (internal panels, client-facing rounds for a deployed resource) without
    # minting a throwaway candidate record.
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True)
    interviewee_user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    company_id = Column(String, ForeignKey("companies.id"), nullable=True)
    engagement_id = Column(String, ForeignKey("candidate_engagements.id", ondelete="SET NULL"), nullable=True)
    # The requirement/opening this interview is against. Connects the pipeline
    # Client → Requirement(JD) → Interview → Candidate.
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True)

    stage = Column(String, nullable=False)  # screening|l1|l2|managerial|final|offer
    status = Column(String, nullable=False, default="scheduled")
    # scheduled|completed|on_hold|next_round|cancelled|no_show
    format = Column(String, nullable=True)   # 'virtual' | 'in_person'
    location = Column(String, nullable=True) # room/address (in-person) or note
    scheduled_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    # Linked calendar meeting (auto-created when scheduled with a candidate email).
    meeting_id = Column(String, ForeignKey("meetings.id", ondelete="SET NULL"), nullable=True)

    interviewer_user_ids = Column(JSONB, nullable=True)  # list of user uuids
    score = Column(Float, nullable=True)
    feedback = Column(Text, nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    created_by = Column(String, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("interviews_candidate_idx", "candidate_id"),
        Index("interviews_interviewee_user_idx", "interviewee_user_id"),
        Index("interviews_company_idx", "company_id"),
        Index("interviews_engagement_idx", "engagement_id"),
        Index("interviews_jd_idx", "jd_id"),
        Index("interviews_stage_idx", "stage"),
        Index("interviews_scheduled_at_idx", "scheduled_at"),
        Index("interviews_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class InterviewReport(Base):
    """Recruiter/BD-authored report on an interview that an admin approves.

    Captures the recommendation + feedback for an interview in the
    Client → Requirement(JD) → Interview → Candidate pipeline. The recruiter or
    BD submits it; an admin reviews (approve / reject / request revision) and
    leaves their own feedback. Denormalised candidate/jd/company ids let the
    Report Management view render the whole pipeline row without extra joins.
    """
    __tablename__ = "interview_reports"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    interview_id = Column(String, ForeignKey("interviews.id", ondelete="CASCADE"), nullable=False)
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False)
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True)
    company_id = Column(String, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)

    # Author (recruiter / BD) content.
    summary = Column(Text, nullable=True)              # what happened in the interview
    recommendation = Column(String, nullable=True)     # proceed | hold | reject | (free)
    rating = Column(Float, nullable=True)              # optional 0..5

    status = Column(String, nullable=False, default="pending")
    # pending | approved | rejected | needs_revision

    submitted_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    # Admin reviewer outcome.
    approver_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approver_feedback = Column(Text, nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("interview_reports_interview_idx", "interview_id"),
        Index("interview_reports_candidate_idx", "candidate_id"),
        Index("interview_reports_jd_idx", "jd_id"),
        Index("interview_reports_status_idx", "status"),
        Index("interview_reports_submitted_by_idx", "submitted_by_id"),
    )


class InterviewReportStep(Base):
    """Append-only audit log of actions on an interview report."""
    __tablename__ = "interview_report_steps"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    report_id = Column(String, ForeignKey("interview_reports.id", ondelete="CASCADE"), nullable=False)
    step = Column(String, nullable=False)
    # submitted | approved | rejected | revision_requested | edited | note
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("interview_report_steps_report_idx", "report_id"),
        Index("interview_report_steps_step_idx", "step"),
    )
