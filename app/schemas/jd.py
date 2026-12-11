from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, date


JDStatus = Literal["open", "on_hold", "filled", "cancelled"]
JDAssignmentStatus = Literal[
    "submitted", "interviewing", "offered", "placed", "rejected", "withdrawn",
]
Seniority = Literal["junior", "mid", "senior", "lead", "principal"]
EmploymentType = Literal["full_time", "contract", "c2h", "part_time"]
JDPriority = Literal["high", "medium", "low"]


class JDCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: Optional[str] = None
    client_company_id: Optional[str] = None
    department: Optional[str] = None
    location: Optional[str] = None
    seniority: Optional[Seniority] = None
    employment_type: Optional[EmploymentType] = None
    rate_or_salary: Optional[str] = None
    # Internal monthly ceiling; vendor margin is measured against it.
    budget_monthly: Optional[float] = None
    budget_currency: Optional[str] = None
    priority: Optional[JDPriority] = None
    positions: int = Field(default=1, ge=1, le=999)
    required_skills: List[str] = []
    nice_to_have_skills: List[str] = []
    years_of_experience_min: Optional[int] = Field(default=None, ge=0, le=80)
    years_of_experience_max: Optional[int] = Field(default=None, ge=0, le=80)
    assigned_to_user_id: Optional[str] = None
    handler_user_id: Optional[str] = None
    due_date: Optional[date] = None
    custom_fields: Optional[Dict[str, Any]] = None
    interview_plan: Optional[Dict[str, Any]] = None


class JDUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    client_company_id: Optional[str] = None
    department: Optional[str] = None
    location: Optional[str] = None
    seniority: Optional[Seniority] = None
    employment_type: Optional[EmploymentType] = None
    rate_or_salary: Optional[str] = None
    # Internal monthly ceiling; vendor margin is measured against it.
    budget_monthly: Optional[float] = None
    budget_currency: Optional[str] = None
    priority: Optional[JDPriority] = None
    positions: Optional[int] = Field(default=None, ge=1, le=999)
    required_skills: Optional[List[str]] = None
    nice_to_have_skills: Optional[List[str]] = None
    years_of_experience_min: Optional[int] = None
    years_of_experience_max: Optional[int] = None
    status: Optional[JDStatus] = None
    handler_user_id: Optional[str] = None
    due_date: Optional[date] = None
    custom_fields: Optional[Dict[str, Any]] = None
    interview_plan: Optional[Dict[str, Any]] = None
    # Careers page switch (/apply). Listed publicly only while status is open.
    apply_enabled: Optional[bool] = None


class JDAssignToUser(BaseModel):
    user_id: str
    note: Optional[str] = None


class JDRecruitersSet(BaseModel):
    """Replace the additional-recruiter set (primary excluded automatically)."""
    user_ids: List[str] = []


class JDOut(BaseModel):
    id: str
    code: str
    title: str
    description: Optional[str] = None
    client_company_id: Optional[str] = None
    client_company_name: Optional[str] = None
    # The client's analyser template, so linking a requirement can auto-select
    # step 3 without a second lookup. None → the analyser uses the house default.
    client_resume_template_code: Optional[str] = None
    department: Optional[str] = None
    location: Optional[str] = None
    seniority: Optional[str] = None
    employment_type: Optional[str] = None
    rate_or_salary: Optional[str] = None
    # Internal monthly ceiling; vendor margin is measured against it.
    budget_monthly: Optional[float] = None
    budget_currency: Optional[str] = None
    priority: Optional[str] = None
    # Openings, and how many are filled (submissions in "placed").
    positions: int = 1
    placed_count: int = 0
    required_skills: List[str] = []
    nice_to_have_skills: List[str] = []
    years_of_experience_min: Optional[int] = None
    years_of_experience_max: Optional[int] = None
    status: str
    assigned_to_user_id: Optional[str] = None
    assigned_to_user_name: Optional[str] = None
    handler_user_id: Optional[str] = None
    handler_user_name: Optional[str] = None
    assigned_at: Optional[datetime] = None
    assigned_by_id: Optional[str] = None
    due_date: Optional[date] = None
    published_at: Optional[datetime] = None
    created_by_id: Optional[str] = None
    created_by_user_name: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    interview_plan: Optional[Dict[str, Any]] = None
    submission_count: int = 0
    # Careers page: is it accepting public applications, since when, and how
    # many people applied online (profiles with source = public_apply).
    apply_enabled: bool = False
    apply_opened_at: Optional[datetime] = None
    applicant_count: int = 0
    # Additional recruiters ({user_id, name}); primary stays assigned_to_*.
    co_recruiters: List[dict] = []
    comment_count: int = 0
    created_at: datetime
    updated_at: datetime


class JDSearchRequest(BaseModel):
    q: Optional[str] = None
    status: Optional[List[JDStatus]] = None
    assigned_to_user_id: Optional[str] = None  # "me" -> self, "unassigned" -> null
    client_company_id: Optional[str] = None
    skills_any: Optional[List[str]] = None
    limit: int = 100
    offset: int = 0


# ─── Submissions ─────────────────────────────────────────────────────────
class JDSubmissionCreate(BaseModel):
    candidate_id: str
    notes: Optional[str] = None
    resume_run_id: Optional[str] = None


class JDTemplateOverride(BaseModel):
    """Telemetry: the recruiter replaced the client-derived resume template."""
    from_code: str
    to_code: str
    client: Optional[str] = None


class JDAttachRun(BaseModel):
    """Attach a succeeded analyser run to a requirement as an in-process
    profile. The candidate row is created/deduped server-side from the run's
    parsed resume — the recruiter never fills a candidate form."""
    run_id: str


class JDSubmissionUpdate(BaseModel):
    status: Optional[JDAssignmentStatus] = None
    notes: Optional[str] = None
    resume_run_id: Optional[str] = None


class DuplicateMatchOut(BaseModel):
    candidate_id: str
    candidate_name: Optional[str] = None
    reason: str                       # email | phone | resume | name
    tier: str                         # strong | possible
    detail: str
    # Where else this person already sits, so the warning is actionable:
    # "already on this requirement, submitted by X".
    on_this_jd: bool = False
    submitted_by_name: Optional[str] = None
    submitted_at: Optional[datetime] = None
    vendor_company_name: Optional[str] = None


class DuplicateCheckRequest(BaseModel):
    candidate_id: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    name: Optional[str] = None


class DuplicateDismissRequest(BaseModel):
    candidate_id: str
    other_candidate_id: str
    note: Optional[str] = None


class FirstContactOut(BaseModel):
    """Submission order on a requirement — 'first submission wins' as a fact."""
    candidate_id: str
    candidate_name: Optional[str] = None
    jd_id: str
    submitted_at: datetime
    submitted_by_name: Optional[str] = None
    vendor_company_name: Optional[str] = None
    is_first: bool
    identity: Optional[str] = None


class JDSubmissionOut(BaseModel):
    id: str
    jd_id: str
    candidate_id: str
    candidate_name: Optional[str] = None
    candidate_email: Optional[str] = None
    candidate_phone: Optional[str] = None
    candidate_tech_stack: Optional[List[str]] = None
    candidate_yoe: Optional[int] = None
    status: str
    resume_run_id: Optional[str] = None
    resume_run_score_pct: Optional[int] = None
    # Fallback CV for manually-added profiles (no analyser run): the
    # candidate's uploaded resume document.
    candidate_resume_document_id: Optional[str] = None
    # Where the profile came from. Vendor-sourced profiles carry the vendor's
    # name so the team can tell them from own-bench ones at a glance.
    vendor_company_id: Optional[str] = None
    vendor_company_name: Optional[str] = None
    notes: Optional[str] = None
    submitted_by_id: Optional[str] = None
    # null = added by a recruiter; "public_apply" = applied on the careers
    # page, with what they told us in `application`.
    source: Optional[str] = None
    application: Optional[Dict[str, Any]] = None
    # Latest AI screening for this candidate ON THIS REQUIREMENT (advisory
    # only — a human decides). Read-only projection: screening_sessions
    # already carries jd_id, so nothing is duplicated or migrated.
    screening_id: Optional[str] = None
    screening_status: Optional[str] = None
    screening_score: Optional[float] = None
    screening_recommendation: Optional[str] = None
    screening_completed_at: Optional[datetime] = None
    submitted_at: datetime
    decided_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
