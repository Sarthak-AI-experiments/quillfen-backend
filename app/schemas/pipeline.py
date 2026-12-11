from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, date


# ── Pipeline board ──────────────────────────────────────────────────────────

class BoardSection(BaseModel):
    order: List[str]
    columns: Dict[str, List[Dict[str, Any]]]


class BoardResponse(BaseModel):
    leads: BoardSection
    opportunities: BoardSection


class StallFinding(BaseModel):
    opportunity_id: str
    lead_id: str
    state: str
    sla_days: int
    idle_days: float
    escalated: bool


# ── Handover checklist (M6) ─────────────────────────────────────────────────

class HandoverUpdate(BaseModel):
    agreed_terms: Optional[str] = None
    onboarding_date: Optional[date] = None
    status: Optional[Literal["open", "in_progress", "done"]] = None
    notes: Optional[str] = None


class HandoverOut(BaseModel):
    id: str
    opportunity_id: str
    requirement_summary: Optional[str] = None
    agreed_terms: Optional[str] = None
    onboarding_date: Optional[date] = None
    status: str
    notes: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime


# ── Profile-pack tracker (M6) ───────────────────────────────────────────────

PackStatus = Literal["sent", "shortlisted", "rejected", "interview", "feedback_pending"]


class ProfilePackCreate(BaseModel):
    opportunity_id: str
    candidate_id: Optional[str] = None
    candidate_name: Optional[str] = None
    discovery_meeting_at: Optional[datetime] = None


class ProfilePackUpdate(BaseModel):
    status: Optional[PackStatus] = None
    client_feedback: Optional[str] = None


class ProfilePackOut(BaseModel):
    id: str
    opportunity_id: str
    candidate_id: Optional[str] = None
    candidate_name: Optional[str] = None
    status: str
    sent_at: Optional[datetime] = None
    discovery_meeting_at: Optional[datetime] = None
    client_feedback: Optional[str] = None
    feedback_at: Optional[datetime] = None
    # Computed SLA state: hours since discovery meeting, and breach flags.
    sla_hours_elapsed: Optional[float] = None
    sla_due_soon: bool = False    # within 24–48h window, no feedback yet
    sla_breached: bool = False    # > 48h, no feedback
    created_at: datetime
    updated_at: datetime


# ── Opportunity document workflow (M6) ──────────────────────────────────────

DocType = Literal["proposal", "sow", "profile_pack", "agreement"]
DocStatus = Literal["draft", "sent", "viewed", "signed", "declined"]


class OppDocRegister(BaseModel):
    opportunity_id: str
    name: str
    s3_key: str
    doc_type: DocType
    content_type: Optional[str] = None
    size_bytes: Optional[int] = None


class OppDocStatusUpdate(BaseModel):
    status: DocStatus


class OppDocOut(BaseModel):
    id: str
    opportunity_id: str
    name: str
    doc_type: Optional[str] = None
    version: int
    status: Optional[str] = None
    sent_at: Optional[datetime] = None
    signed_at: Optional[datetime] = None
    content_type: Optional[str] = None
    size_bytes: Optional[int] = None
    uploaded_by: Optional[str] = None
    created_at: datetime
