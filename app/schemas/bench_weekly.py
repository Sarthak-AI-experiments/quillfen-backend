from datetime import date, datetime
from typing import Optional, List, Literal
from pydantic import BaseModel, Field, model_validator


BenchWeeklyStatus = Literal[
    "draft", "submitted", "manager_feedback", "mentor_verified", "mentor_rejected",
]
ManagerReadiness = Literal["ready", "not_ready", "needs_improvement"]
MentorDecision = Literal["approve", "reject"]


class BenchWeeklyCreate(BaseModel):
    """Either user_id or candidate_id, not both."""
    user_id: Optional[str] = None
    candidate_id: Optional[str] = None
    week_start: date
    assigned_mentor_id: Optional[str] = None

    @model_validator(mode="after")
    def _exactly_one_subject(self):
        if bool(self.user_id) == bool(self.candidate_id):
            raise ValueError("Provide exactly one of user_id or candidate_id")
        return self


class ResourceUpdate(BaseModel):
    """Step 1 payload — the resource fills these in."""
    resource_targets: Optional[str] = Field(default=None, max_length=4000)
    resource_progress: Optional[str] = Field(default=None, max_length=4000)
    resource_summary: Optional[str] = Field(default=None, max_length=4000)
    resource_blockers: Optional[str] = Field(default=None, max_length=4000)


class ManagerFeedback(BaseModel):
    """Step 2 payload — manager fills these in after the resource has submitted."""
    manager_feedback: Optional[str] = Field(default=None, max_length=4000)
    manager_remarks: Optional[str] = Field(default=None, max_length=4000)
    manager_readiness: Optional[ManagerReadiness] = None


class MentorVerification(BaseModel):
    """Step 3 payload — mentor verifies + decides."""
    mentor_remarks: Optional[str] = Field(default=None, max_length=4000)
    mentor_recommendations: Optional[str] = Field(default=None, max_length=4000)
    mentor_decision: MentorDecision


class BenchWeeklyOut(BaseModel):
    id: str
    user_id: Optional[str] = None
    candidate_id: Optional[str] = None
    week_start: date
    assigned_mentor_id: Optional[str] = None
    status: str
    resource_targets: Optional[str] = None
    resource_progress: Optional[str] = None
    resource_summary: Optional[str] = None
    resource_blockers: Optional[str] = None
    manager_id: Optional[str] = None
    manager_feedback: Optional[str] = None
    manager_remarks: Optional[str] = None
    manager_readiness: Optional[str] = None
    mentor_remarks: Optional[str] = None
    mentor_recommendations: Optional[str] = None
    mentor_decision: Optional[str] = None
    submitted_at: Optional[datetime] = None
    manager_at: Optional[datetime] = None
    mentor_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class BenchWeeklyListResponse(BaseModel):
    rows: List[BenchWeeklyOut]
    total: int
