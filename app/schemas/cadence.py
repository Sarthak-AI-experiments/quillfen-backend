from pydantic import BaseModel, Field
from typing import Optional, List, Literal, Any
from datetime import datetime


CadenceStatus = Literal["draft", "active", "archived"]
EnrollmentStatus = Literal["active", "paused", "completed", "cancelled"]
StepRunStatus = Literal["pending", "sent", "skipped", "failed"]
SkipOp = Literal["equals", "not_equals", "in", "not_in", "blank", "not_blank", "contains", "not_contains"]


class SkipCondition(BaseModel):
    field: str = Field(description="lead.<column> or custom.<key>")
    op: SkipOp = "equals"
    value: Optional[Any] = None


class CadenceStep(BaseModel):
    order: int
    kind: Literal["email"] = "email"
    delay_days: int = Field(ge=0, default=0)
    subject_template: str = Field(min_length=1, max_length=500)
    body_template: str = Field(min_length=1)
    skip_if: Optional[SkipCondition] = None


class CadenceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    status: CadenceStatus = "draft"
    steps: List[CadenceStep] = []


class CadenceUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    status: Optional[CadenceStatus] = None
    steps: Optional[List[CadenceStep]] = None


class CadenceOut(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    status: str
    steps: List[CadenceStep]
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class EnrollmentCreate(BaseModel):
    cadence_id: str
    lead_id: str


class EnrollmentOut(BaseModel):
    id: str
    cadence_id: str
    lead_id: str
    owner_id: str
    status: str
    current_step_index: int
    paused_reason: Optional[str] = None
    started_at: datetime
    last_advanced_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class StepRunOut(BaseModel):
    id: str
    enrollment_id: str
    step_index: int
    scheduled_at: datetime
    sent_at: Optional[datetime] = None
    gmail_message_id: Optional[str] = None
    status: str
    error: Optional[str] = None
