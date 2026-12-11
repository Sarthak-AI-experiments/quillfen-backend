"""Resume machinery — templates and analyser runs.

Extracted from models/bench.py (2026-08-30, Bench-to-Billing step 2): JD
submissions and the analyser depend on these, the bench does not — the old
co-location blocked deleting the dead bench tables. Zero schema change.
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, Integer, Float, Boolean
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base



class ResumeTemplate(Base):
    """Admin-managed jinja2 docx templates. The LLM produces a structured JSON
    of resume content; we render it through `docxtpl` to produce a docx."""
    __tablename__ = "resume_templates"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code = Column(String, nullable=False, unique=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    category = Column(String, nullable=True)  # backend | frontend | data | general …

    s3_key = Column(String, nullable=False)
    filename = Column(String, nullable=False)
    uploaded_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    active = Column(Boolean, nullable=False, default=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("resume_templates_active_idx", "active"),
        Index("resume_templates_category_idx", "category"),
    )


class ResumeRun(Base):
    """Audit row for every analyser call. The actual rewritten docx replaces
    the candidate's CV; this row tracks what happened, score, tokens, etc."""
    __tablename__ = "resume_runs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    # Nullable: stateless ad-hoc analyser runs aren't tied to a candidate.
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True)
    template_id = Column(String, ForeignKey("resume_templates.id", ondelete="SET NULL"), nullable=True)
    # Async/HTML-template flow: not all templates are DB rows, so capture the
    # code separately. Lets the polling endpoint re-render preview HTML
    # without the client re-posting the template.
    html_template_code = Column(String, nullable=True)
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # JD captured for traceability
    jd_text = Column(Text, nullable=True)
    jd_filename = Column(String, nullable=True)

    # Source CV captured at run time (s3 key from candidate.resume_document_id at the moment)
    source_cv_s3_key = Column(String, nullable=True)
    source_cv_filename = Column(String, nullable=True)

    status = Column(String, nullable=False, default="running")  # running | succeeded | failed
    error = Column(Text, nullable=True)

    score_pct = Column(Integer, nullable=True)
    recommendations = Column(JSONB, nullable=True)  # list[str]
    structured_resume = Column(JSONB, nullable=True)  # parsed by LLM
    output_s3_key = Column(String, nullable=True)
    output_filename = Column(String, nullable=True)

    model = Column(String, nullable=True)
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)
    total_tokens = Column(Integer, nullable=True)
    duration_ms = Column(Integer, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("resume_runs_candidate_idx", "candidate_id"),
        Index("resume_runs_actor_idx", "actor_id"),
        Index("resume_runs_status_idx", "status"),
    )
