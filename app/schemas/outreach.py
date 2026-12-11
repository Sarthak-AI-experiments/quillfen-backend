from pydantic import BaseModel, Field
from typing import Optional, Literal, List, Any
from datetime import datetime, date


CallOutcome = Literal["connected", "voicemail", "no_answer"]
LinkedInAction = Literal["request_sent", "accepted", "message_sent"]
TouchType = Literal["email_out", "email_in", "call", "linkedin_touch", "meeting", "note"]
Direction = Literal["outbound", "inbound"]


class TouchOut(BaseModel):
    id: str
    entity_type: str
    entity_id: str
    touch_type: Optional[str] = None
    direction: Optional[str] = None
    outcome: Optional[str] = None
    contact_id: Optional[str] = None
    template_id: Optional[str] = None
    occurred_at: Optional[datetime] = None
    next_action_date: Optional[date] = None
    created_at: datetime


class CallLogRequest(BaseModel):
    lead_id: str
    outcome: CallOutcome
    contact_id: Optional[str] = None
    next_action_date: Optional[date] = None
    occurred_at: Optional[datetime] = None
    override_reason: Optional[str] = None


class LinkedInLogRequest(BaseModel):
    lead_id: str
    action: LinkedInAction
    contact_id: Optional[str] = None
    next_action_date: Optional[date] = None


class EmailTouchRequest(BaseModel):
    lead_id: str
    direction: Direction = "outbound"
    outcome: Optional[str] = None
    contact_id: Optional[str] = None
    template_id: Optional[str] = None
    next_action_date: Optional[date] = None
    occurred_at: Optional[datetime] = None
    override_reason: Optional[str] = None


class SendWindowCheckResponse(BaseModel):
    in_window: bool
    allowed: bool
    contact_timezone: Optional[str] = None


class ComplianceOverrideRow(BaseModel):
    id: str
    user_id: Optional[str] = None
    lead_id: Optional[str] = None
    channel: Optional[str] = None
    override_reason: str
    attempted_at: datetime
    contact_timezone: Optional[str] = None


class ComplianceReportResponse(BaseModel):
    total: int
    rows: List[ComplianceOverrideRow]
