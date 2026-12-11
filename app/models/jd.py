"""Job Descriptions + JD-to-candidate submission assignments.

A JobDescription is owned by a recruiter (assigned_to_user_id). Candidates are
submitted to it via JDAssignment rows; each assignment can optionally link to
a ResumeRun (the analyser output that produced the tailored CV).
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, Date, ForeignKey, Index, Integer, Float, Boolean, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class JobDescription(Base):
    __tablename__ = "job_descriptions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code = Column(String, nullable=False, unique=True)  # JD-YYYY-MM-DD-NN (per-day counter; older rows JD-YYYY-NNN)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)

    client_company_id = Column(String, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    department = Column(String, nullable=True)
    location = Column(String, nullable=True)
    seniority = Column(String, nullable=True)         # junior | mid | senior | lead | principal
    employment_type = Column(String, nullable=True)   # full_time | contract | c2h | part_time
    rate_or_salary = Column(String, nullable=True)    # free-form: "$80/hr", "₹25 LPA", etc.
    # Internal monthly budget — the figure vendor margin is measured against.
    # Structured (unlike rate_or_salary) so it can be compared and subtracted.
    # Never sent to a vendor; only the per-share rate is.
    budget_monthly = Column(Float, nullable=True)
    budget_currency = Column(String, nullable=True)
    priority = Column(String, nullable=True)          # high | medium | low
    # Openings on this requirement; "filled / total" is derived against placed submissions.
    positions = Column(Integer, nullable=False, default=1, server_default="1")

    required_skills = Column(JSONB, nullable=False, default=list, server_default="[]")
    nice_to_have_skills = Column(JSONB, nullable=False, default=list, server_default="[]")
    years_of_experience_min = Column(Integer, nullable=True)
    years_of_experience_max = Column(Integer, nullable=True)

    status = Column(String, nullable=False, default="open")  # open | on_hold | filled | cancelled

    # Ownership / assignment
    assigned_to_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Accountable owner of the requirement, distinct from the sourcing recruiter.
    handler_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    assigned_at = Column(DateTime(timezone=True), nullable=True)
    assigned_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    due_date = Column(Date, nullable=True)
    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Internal "published" state (no external push yet — see careers/LinkedIn stubs).
    published_at = Column(DateTime(timezone=True), nullable=True)
    # Careers page (/apply): the recruiter's switch. Only OPEN requirements
    # with this on are listed publicly; flipping it stamps apply_opened_at so
    # the public list can say "posted 3 days ago" without touching published_at.
    apply_enabled = Column(Boolean, nullable=False, default=False, server_default="false")
    apply_opened_at = Column(DateTime(timezone=True), nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")
    # Fixed interview plan (migration 0162). When set, the AI Screener asks
    # exactly this instead of planning from JD x resume: kind=knowledge_check
    # (sections of questions + answer key) or kind=practice (persona, facts,
    # asks, a pool of objections each call draws from). See screening.fixed_plan_blueprint.
    interview_plan = Column(JSONB, nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("jds_code_idx", "code"),
        Index("jds_status_idx", "status"),
        Index("jds_assigned_to_idx", "assigned_to_user_id"),
        Index("jds_handler_idx", "handler_user_id"),
        Index("jds_priority_idx", "priority"),
        Index("jds_client_idx", "client_company_id"),
        Index("jds_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
        Index("job_descriptions_apply_enabled_idx", "apply_enabled"),
    )


class JDRecruiter(Base):
    """Additional recruiters working a requirement. The primary recruiter
    stays on JobDescription.assigned_to_user_id — single association is the
    default path; this table only holds the extras."""
    __tablename__ = "jd_recruiters"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    added_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    added_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("jd_recruiters_jd_idx", "jd_id"),
        Index("jd_recruiters_user_idx", "user_id"),
        UniqueConstraint("jd_id", "user_id", name="jd_recruiters_uniq"),
    )


class JDAssignment(Base):
    """A candidate submitted (or being considered) for a JD."""
    __tablename__ = "jd_assignments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="CASCADE"), nullable=False)
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False)

    status = Column(String, nullable=False, default="submitted")
    # submitted | interviewing | offered | placed | rejected | withdrawn

    # Optional link to the ResumeRun that produced the tailored CV for this submission
    resume_run_id = Column(String, ForeignKey("resume_runs.id", ondelete="SET NULL"), nullable=True)

    notes = Column(Text, nullable=True)
    # Where this profile came from, when it wasn't a recruiter typing it in:
    # which vendor share delivered it, and what they asked for. The rate was
    # previously buried in `notes` as text, so it couldn't be compared against
    # the requirement budget or rolled into vendor margin (2026-08-28).
    vendor_share_id = Column(String, ForeignKey("jd_vendor_shares.id", ondelete="SET NULL"), nullable=True)
    quoted_monthly_rate = Column(Float, nullable=True)
    quoted_currency = Column(String, nullable=True)
    submitted_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Where the profile came from: null = a recruiter added it; "public_apply"
    # = the candidate applied on the careers page. `application` keeps what
    # they told us beyond the candidate row (notice period, expected CTC,
    # links, cover note) — read-only evidence for the recruiter.
    source = Column(String, nullable=True)
    application = Column(JSONB, nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    decided_at = Column(DateTime(timezone=True), nullable=True)

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        # One active submission per (jd, candidate) — re-submitting after a rejection
        # works because we soft-delete and create a new row.
        Index("jd_assignments_jd_candidate_idx", "jd_id", "candidate_id"),
        Index("jd_assignments_status_idx", "status"),
        Index("jd_assignments_jd_idx", "jd_id"),
        Index("jd_assignments_candidate_idx", "candidate_id"),
        Index("jd_assignments_vendor_share_idx", "vendor_share_id"),
        Index("jd_assignments_source_idx", "source"),
    )
