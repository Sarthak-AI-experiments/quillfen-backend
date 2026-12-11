from pydantic import BaseModel, EmailStr, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime

from app.schemas.lead import FilterModelEntry, SortModelEntry


CandidateStatus = Literal["active", "on_hold", "placed", "rejected", "withdrawn"]
CandidateType = Literal["V", "MR"]  # V = Vendor, MR = Managed Resource
EngagementType = Literal["vendor_submission", "client_pursuit", "placement"]
EngagementStatus = Literal["active", "paused", "closed"]


class CandidateCreate(BaseModel):
    full_name: str = Field(min_length=1, max_length=200)
    primary_email: Optional[EmailStr] = None
    primary_phone: Optional[str] = Field(default=None, max_length=40)
    current_title: Optional[str] = None
    current_company: Optional[str] = None
    location: Optional[str] = None
    tech_stack: Optional[List[str]] = None
    expertise: Optional[str] = None
    years_of_experience: Optional[int] = Field(default=None, ge=0, le=80)
    status: CandidateStatus = "active"
    candidate_type: Optional[CandidateType] = None
    vendor_company_id: Optional[str] = None
    source: Optional[str] = None
    notes: Optional[str] = None
    tags: Optional[List[str]] = None
    resume_document_id: Optional[str] = None
    owner_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class CandidateUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    primary_email: Optional[EmailStr] = None
    primary_phone: Optional[str] = Field(default=None, max_length=40)
    current_title: Optional[str] = None
    current_company: Optional[str] = None
    location: Optional[str] = None
    tech_stack: Optional[List[str]] = None
    expertise: Optional[str] = None
    years_of_experience: Optional[int] = Field(default=None, ge=0, le=80)
    status: Optional[CandidateStatus] = None
    candidate_type: Optional[CandidateType] = None
    vendor_company_id: Optional[str] = None
    source: Optional[str] = None
    notes: Optional[str] = None
    tags: Optional[List[str]] = None
    resume_document_id: Optional[str] = None
    owner_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class CandidateOut(BaseModel):
    id: str
    full_name: str
    primary_email: Optional[str] = None
    primary_phone: Optional[str] = None
    current_title: Optional[str] = None
    current_company: Optional[str] = None
    location: Optional[str] = None
    tech_stack: Optional[List[str]] = None
    expertise: Optional[str] = None
    years_of_experience: Optional[int] = None
    status: str
    candidate_type: Optional[str] = None
    vendor_company_id: Optional[str] = None
    talent_pool: bool = False
    source: Optional[str] = None
    notes: Optional[str] = None
    tags: Optional[List[str]] = None
    resume_document_id: Optional[str] = None
    owner_id: Optional[str] = None
    created_by: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime


class CandidateListRequest(BaseModel):
    start_row: int = 0
    end_row: int = 100
    sort_model: List[SortModelEntry] = []
    filter_model: Dict[str, FilterModelEntry] = {}
    quick_search: Optional[str] = None


class CandidateListResponse(BaseModel):
    rows: List[CandidateOut]
    total: int


class CandidateHireRequest(BaseModel):
    """Promote a candidate into onboarding (creates the person + onboarding)."""
    email: Optional[EmailStr] = None   # defaults to candidate.primary_email
    name: Optional[str] = None         # defaults to candidate.full_name
    role_title: Optional[str] = None   # defaults to candidate.current_title
    department: Optional[str] = None
    profile_id: Optional[str] = None
    manager_id: Optional[str] = None
    hire_date: Optional[str] = None    # ISO date
    send_invite: bool = True


class CandidateHireResponse(BaseModel):
    user_id: str
    onboarding_id: Optional[str] = None


class CandidateRejectRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)
    send_email: bool = False
    add_to_talent_pool: bool = True


class CandidateBulkUpdateItem(BaseModel):
    id: str
    patch: CandidateUpdate


class CandidateBulkUpdateRequest(BaseModel):
    """Either per-row `items` OR `filter_model` + `patch`."""
    items: Optional[List[CandidateBulkUpdateItem]] = None
    filter_model: Optional[Dict[str, FilterModelEntry]] = None
    quick_search: Optional[str] = None
    patch: Optional[CandidateUpdate] = None


class EngagementCreate(BaseModel):
    company_id: str
    engagement_type: EngagementType
    role_title: Optional[str] = None
    status: EngagementStatus = "active"
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    notes: Optional[str] = None


class EngagementUpdate(BaseModel):
    engagement_type: Optional[EngagementType] = None
    role_title: Optional[str] = None
    status: Optional[EngagementStatus] = None
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    notes: Optional[str] = None


class EngagementOut(BaseModel):
    id: str
    candidate_id: str
    company_id: str
    engagement_type: str
    role_title: Optional[str] = None
    status: str
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime
