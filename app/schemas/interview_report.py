from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime


InterviewReportStatus = Literal["pending", "approved", "rejected", "needs_revision"]
ReportDecision = Literal["approve", "reject", "request_revision"]


class InterviewReportCreate(BaseModel):
    interview_id: str
    summary: Optional[str] = None
    recommendation: Optional[str] = Field(default=None, max_length=120)
    rating: Optional[float] = Field(default=None, ge=0, le=5)
    custom_fields: Optional[Dict[str, Any]] = None


class InterviewReportUpdate(BaseModel):
    """Author edits their own report while it's still pending/needs_revision."""
    summary: Optional[str] = None
    recommendation: Optional[str] = Field(default=None, max_length=120)
    rating: Optional[float] = Field(default=None, ge=0, le=5)
    custom_fields: Optional[Dict[str, Any]] = None


class InterviewReportDecision(BaseModel):
    action: ReportDecision
    feedback: Optional[str] = Field(default=None, max_length=2000)


class InterviewReportListRequest(BaseModel):
    status: Optional[List[InterviewReportStatus]] = None
    candidate_id: Optional[str] = None
    jd_id: Optional[str] = None
    company_id: Optional[str] = None
    # When true, restrict to reports the caller submitted (recruiter's own view).
    mine: bool = False
    limit: int = 100
    offset: int = 0


class InterviewReportOut(BaseModel):
    id: str
    interview_id: str
    candidate_id: str
    jd_id: Optional[str] = None
    company_id: Optional[str] = None
    summary: Optional[str] = None
    recommendation: Optional[str] = None
    rating: Optional[float] = None
    status: str
    submitted_by_id: Optional[str] = None
    submitted_at: datetime
    approver_id: Optional[str] = None
    approver_feedback: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    custom_fields: Dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime


class InterviewReportStepOut(BaseModel):
    id: str
    report_id: str
    step: str
    actor_id: Optional[str] = None
    note: Optional[str] = None
    created_at: datetime
