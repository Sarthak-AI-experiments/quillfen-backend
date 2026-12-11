from datetime import datetime
from typing import Optional, List, Literal
from pydantic import BaseModel, Field


ReviewerRole = Literal["line_manager", "resource_manager"]


class TimesheetFeedbackUpsert(BaseModel):
    body: str = Field(min_length=1, max_length=10000)


class TimesheetFeedbackOut(BaseModel):
    id: str
    timesheet_id: str
    reviewer_id: Optional[str] = None
    reviewer_role: str
    body: str
    created_at: datetime
    updated_at: datetime


class TimesheetFeedbackListResponse(BaseModel):
    rows: List[TimesheetFeedbackOut]
