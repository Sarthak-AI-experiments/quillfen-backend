"""Resume machinery schemas — extracted from schemas/bench.py (2026-08-30
demolition): the bench schemas died with the bench; these serve the analyser
and templates, which are very much alive.
"""
from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime


BenchStatus = Literal["available", "on_assignment", "unavailable"]



# ─── Resume templates ────────────────────────────────────────────────────
class ResumeTemplateCreate(BaseModel):
    code: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    category: Optional[str] = None
    s3_key: str         # client uploads via /uploads/presign first
    filename: str


class ResumeTemplateUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    active: Optional[bool] = None


class ResumeTemplateOut(BaseModel):
    id: str
    code: str
    name: str
    description: Optional[str] = None
    category: Optional[str] = None
    s3_key: str
    filename: str
    uploaded_by_id: Optional[str] = None
    active: bool
    created_at: datetime
    updated_at: datetime


# ─── Resume runs ─────────────────────────────────────────────────────────
class ResumeAnalyzeRequest(BaseModel):
    candidate_id: str
    template_id: str
    # One of these three JD sources must be set. Priority: jd_id > jd_text > jd_s3_key.
    jd_id: Optional[str] = None      # use a saved JobDescription
    jd_text: Optional[str] = None
    jd_s3_key: Optional[str] = None  # presigned-uploaded file (PDF or docx)
    jd_filename: Optional[str] = None


class ResumeAnalyzeAdhocRequest(BaseModel):
    """Stateless analyse — caller uploads CV via /uploads/presign, optionally a JD file too,
    or pastes JD text / picks a saved JD. Result is returned directly; nothing is persisted
    to a candidate."""
    template_id: str
    cv_s3_key: str
    cv_filename: str
    jd_id: Optional[str] = None
    jd_text: Optional[str] = None
    jd_s3_key: Optional[str] = None
    jd_filename: Optional[str] = None


class ResumeAnalyzeAdhocResponse(BaseModel):
    score_pct: Optional[int] = None
    recommendations: List[str] = []
    output_url: str
    output_filename: str
    model: Optional[str] = None
    total_tokens: Optional[int] = None
    duration_ms: Optional[int] = None


class HtmlTemplateOut(BaseModel):
    code: str
    name: str
    description: str


class ClientTemplateRow(BaseModel):
    company_id: str
    company_name: str
    template_code: Optional[str] = None


class TemplateMappingOut(BaseModel):
    """Client → template mapping. Many clients may share one template."""
    house_template_code: str
    clients: List[ClientTemplateRow] = []


class TemplateMappingSet(BaseModel):
    """Assign one template to many clients at once; null clears the mapping."""
    company_ids: List[str]
    template_code: Optional[str] = None


class ResumePreviewRequest(BaseModel):
    template_code: str
    resume: dict


class ResumeAnalyzeHtmlRequest(BaseModel):
    template_code: str
    cv_s3_key: str
    cv_filename: str
    jd_id: Optional[str] = None
    jd_text: Optional[str] = None
    jd_s3_key: Optional[str] = None
    jd_filename: Optional[str] = None


class ResumeAnalyzeHtmlResponse(BaseModel):
    score_pct: Optional[int] = None              # final/after score
    score_before: Optional[int] = None           # score on original CV (pass 1)
    score_after: Optional[int] = None            # score after auto-applying recs (pass 2)
    recommendations: List[str] = []
    applied_recommendations: List[str] = []      # what was auto-applied (display in UI)
    resume: dict           # the structured JSON the LLM emitted (for client-side edit/preview)
    preview_html: str      # rendered HTML for inline preview (clean)
    preview_html_highlighted: Optional[str] = None  # same HTML with <mark> on added content
    pdf_url: str           # presigned URL for the PDF
    pdf_filename: str
    docx_url: Optional[str] = None       # presigned URL for the DOCX (Word-editable)
    docx_filename: Optional[str] = None
    model: Optional[str] = None
    total_tokens: Optional[int] = None
    duration_ms: Optional[int] = None


class ResumeAnalyzeAsyncOut(BaseModel):
    run_id: str
    status: str  # queued | running | succeeded | failed


class ResumeAnalyzeAdhocStatus(BaseModel):
    """Polling shape for /analyze-adhoc-async/{run_id}. Mirrors the HTML
    variant — while in progress `result` is None; on `succeeded` it holds
    the same payload the sync `/analyze-adhoc` endpoint returns."""
    run_id: str
    status: str  # queued | running | succeeded | failed
    error: Optional[str] = None
    result: Optional["ResumeAnalyzeAdhocResponse"] = None
    queue_position: Optional[int] = None
    queue_size: Optional[int] = None


class ResumeAnalyzeHtmlStatus(BaseModel):
    """Polling shape for /analyze-html-async/{run_id}. While in progress,
    `result` is None; on `succeeded` it holds the same payload the sync
    endpoint would have returned.

    `queue_position`/`queue_size` are populated only when status == "queued"
    so the UI can say "In queue · 2 of 4"."""
    run_id: str
    status: str  # queued | running | succeeded | failed
    error: Optional[str] = None
    result: Optional["ResumeAnalyzeHtmlResponse"] = None
    queue_position: Optional[int] = None  # 1-based; None unless queued
    queue_size: Optional[int] = None      # total queued rows at poll time


class ResumeRunOut(BaseModel):
    id: str
    candidate_id: Optional[str] = None   # null on ad-hoc analyser runs
    candidate_name: Optional[str] = None
    template_id: Optional[str] = None
    template_name: Optional[str] = None
    actor_id: Optional[str] = None
    actor_name: Optional[str] = None
    # What was analysed, and against what — the run's real identity. The
    # output filename is a timestamp, so these are what the UI titles rows with.
    source_cv_filename: Optional[str] = None
    jd_filename: Optional[str] = None
    # First ~160 chars of the pasted JD — answers "90% match to what?"
    jd_excerpt: Optional[str] = None
    # Requirement this run landed on (via attach-run), if any.
    attached_jd_id: Optional[str] = None
    attached_jd_title: Optional[str] = None
    status: str
    error: Optional[str] = None
    score_pct: Optional[int] = None
    recommendations: Optional[List[str]] = None
    output_s3_key: Optional[str] = None
    output_filename: Optional[str] = None
    model: Optional[str] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    duration_ms: Optional[int] = None
    created_at: datetime


class ParseContactRequest(BaseModel):
    """Light prefill for the Add-profile form: extract contact fields from an
    already-uploaded resume."""
    cv_s3_key: str
    cv_filename: str


class ResumeUsageRow(BaseModel):
    actor_id: str
    actor_name: Optional[str] = None
    runs: int
    succeeded: int
    failed: int
    total_tokens: int
    avg_score_pct: Optional[float] = None



# Resolve forward reference (ResumeAnalyzeHtmlStatus -> ResumeAnalyzeHtmlResponse).
ResumeAnalyzeHtmlStatus.model_rebuild()
