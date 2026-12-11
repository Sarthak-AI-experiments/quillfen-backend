from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime


InterviewStage = Literal["screening", "l1", "l2", "managerial", "final", "offer"]
InterviewStatus = Literal[
    "scheduled", "completed", "on_hold", "next_round", "cancelled", "no_show",
]
InterviewFormat = Literal["virtual", "in_person"]


class InterviewCreate(BaseModel):
    # Exactly one subject: candidate_id (external) OR interviewee_user_id (employee).
    candidate_id: Optional[str] = None
    interviewee_user_id: Optional[str] = None
    company_id: Optional[str] = None
    company_name: Optional[str] = None
    engagement_id: Optional[str] = None
    jd_id: Optional[str] = None
    stage: InterviewStage
    status: InterviewStatus = "scheduled"
    format: Optional[InterviewFormat] = None
    location: Optional[str] = None
    scheduled_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    interviewer_user_ids: Optional[List[str]] = None
    score: Optional[float] = None
    feedback: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class InterviewUpdate(BaseModel):
    stage: Optional[InterviewStage] = None
    status: Optional[InterviewStatus] = None
    format: Optional[InterviewFormat] = None
    location: Optional[str] = None
    scheduled_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    company_id: Optional[str] = None
    company_name: Optional[str] = None
    engagement_id: Optional[str] = None
    jd_id: Optional[str] = None
    interviewer_user_ids: Optional[List[str]] = None
    score: Optional[float] = None
    feedback: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class InterviewOut(BaseModel):
    id: str
    candidate_id: Optional[str] = None
    interviewee_user_id: Optional[str] = None
    # Resolved display name of whichever subject is set (candidate or employee).
    subject_name: Optional[str] = None
    subject_kind: Optional[str] = None  # 'candidate' | 'employee'
    company_id: Optional[str] = None
    company_name: Optional[str] = None
    engagement_id: Optional[str] = None
    jd_id: Optional[str] = None
    stage: str
    status: str
    format: Optional[str] = None
    location: Optional[str] = None
    scheduled_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    interviewer_user_ids: Optional[List[str]] = None
    score: Optional[float] = None
    feedback: Optional[str] = None
    meeting_id: Optional[str] = None
    meet_link: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime


class InterviewListRequest(BaseModel):
    """Global, filterable interview list (Interviews tab)."""
    stage: Optional[List[InterviewStage]] = None
    status: Optional[List[InterviewStatus]] = None
    format: Optional[InterviewFormat] = None
    jd_id: Optional[str] = None
    company_id: Optional[str] = None
    candidate_id: Optional[str] = None
    interviewee_user_id: Optional[str] = None
    interviewer_user_id: Optional[str] = None  # someone on the panel
    subject_kind: Optional[Literal["candidate", "employee"]] = None
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None
    limit: int = 100
    offset: int = 0
