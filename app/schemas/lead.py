from pydantic import BaseModel, EmailStr, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime


# 12-state sales machine. `state` is read-only via the generic create/update
# paths — transitions go through the dedicated transition endpoint (state machine,
# server-side validated). New leads always start at NEW.
LeadState = Literal[
    "NEW", "QUALIFIED", "CONTACTED", "IN_FOLLOW_UP", "ENGAGED",
    "MEETING_SCHEDULED", "PROPOSAL_SENT", "NEGOTIATION", "PARKED",
    "CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED",
]
LeadSource = Literal["linkedin", "apollo", "referral", "event", "manual", "other"]
RoleInDeal = Literal["decision_maker", "influencer", "gatekeeper"]


class LeadCreate(BaseModel):
    full_name: str = Field(min_length=1, max_length=200)
    primary_email: Optional[EmailStr] = None
    primary_phone: Optional[str] = Field(default=None, max_length=40)
    source: Optional[LeadSource] = None
    contact_id: Optional[str] = None
    demand_signal: Optional[str] = None
    qual_need: Optional[bool] = None
    qual_authority: Optional[bool] = None
    qual_uses_contract_staffing: Optional[bool] = None
    notes: Optional[str] = None
    tags: Optional[List[str]] = None
    owner_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None
    # Set true to create anyway when duplicates are detected (after user confirms).
    force: bool = False
    # NB: `state` is intentionally NOT settable here — leads start at NEW and
    # advance only through the state-machine transition endpoint.


class LeadQualificationUpdate(BaseModel):
    """The 3-toggle qualification checklist (M1) gating NEW->QUALIFIED."""
    qual_need: Optional[bool] = None
    qual_authority: Optional[bool] = None
    qual_uses_contract_staffing: Optional[bool] = None


class LeadDuplicateMatch(BaseModel):
    id: str
    full_name: str
    primary_email: Optional[str] = None
    state: str
    owner_id: Optional[str] = None


class LeadMergeRequest(BaseModel):
    """Merge `loser_id` into the survivor (the path lead). Keeps all activities."""
    loser_id: str


# ── CSV import (M1) ─────────────────────────────────────────────────────────

class LeadImportParseRequest(BaseModel):
    csv_text: str


class LeadImportParseResponse(BaseModel):
    headers: List[str]
    rows: List[Dict[str, Any]]
    count: int


class LeadImportPreviewRequest(BaseModel):
    csv_text: str
    mapping: Dict[str, str]  # {csv_header: lead_field}


class LeadImportRowReport(BaseModel):
    index: int
    status: str  # ok | error | duplicate
    data: Dict[str, Any] = {}
    errors: List[str] = []
    duplicate_ids: List[str] = []


class LeadImportPreviewResponse(BaseModel):
    total: int
    ok: int
    errors: int
    duplicates: int
    rows: List[LeadImportRowReport]


class LeadImportCommitRequest(BaseModel):
    csv_text: str
    mapping: Dict[str, str]
    owner_id: Optional[str] = None
    include_duplicates: bool = False


class LeadUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    primary_email: Optional[EmailStr] = None
    primary_phone: Optional[str] = Field(default=None, max_length=40)
    source: Optional[LeadSource] = None
    contact_id: Optional[str] = None
    demand_signal: Optional[str] = None
    qual_need: Optional[bool] = None
    qual_authority: Optional[bool] = None
    qual_uses_contract_staffing: Optional[bool] = None
    notes: Optional[str] = None
    tags: Optional[List[str]] = None
    owner_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None  # partial patch
    # NB: `state` is NOT patchable here; use the transition endpoint.


class LeadStateTransitionRequest(BaseModel):
    """Drive a single state-machine transition on a lead."""
    to_state: LeadState
    reason: Optional[str] = None  # required for DISQUALIFIED


class LeadOut(BaseModel):
    id: str
    full_name: str
    primary_email: Optional[str] = None
    primary_phone: Optional[str] = None
    source: Optional[str] = None
    state: str
    contact_id: Optional[str] = None
    demand_signal: Optional[str] = None
    qual_need: Optional[bool] = None
    qual_authority: Optional[bool] = None
    qual_uses_contract_staffing: Optional[bool] = None
    lead_score: Optional[int] = None
    parked_until: Optional[Any] = None
    disqualify_reason: Optional[str] = None
    notes: Optional[str] = None
    tags: Optional[List[str]] = None
    owner_id: Optional[str] = None
    created_by: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime


# ── AG Grid server-side row model query payload ─────────────────────────────


class FilterModelEntry(BaseModel):
    """Single column filter from AG Grid. We accept their shape and translate."""
    filterType: str  # 'text' | 'number' | 'date' | 'set'
    type: Optional[str] = None  # 'contains' | 'equals' | 'greaterThan' | ...
    filter: Optional[Any] = None
    filterTo: Optional[Any] = None
    values: Optional[List[Any]] = None


class SortModelEntry(BaseModel):
    colId: str
    sort: Literal["asc", "desc"]


class LeadListRequest(BaseModel):
    start_row: int = 0
    end_row: int = 100
    sort_model: List[SortModelEntry] = []
    filter_model: Dict[str, FilterModelEntry] = {}
    quick_search: Optional[str] = None
    # Convenience filter for the reports page. "me" resolves to the caller.
    owner_id: Optional[str] = None


class LeadListResponse(BaseModel):
    rows: List[LeadOut]
    total: int


class LeadBulkUpdateItem(BaseModel):
    id: str
    patch: LeadUpdate


class LeadBulkUpdateRequest(BaseModel):
    """Either pass per-row `items` or a `filter_model` + `patch` to update by query."""
    items: Optional[List[LeadBulkUpdateItem]] = None
    filter_model: Optional[Dict[str, FilterModelEntry]] = None
    quick_search: Optional[str] = None
    patch: Optional[LeadUpdate] = None


class LeadBulkDeleteRequest(BaseModel):
    """Either ids OR filter_model+quick_search."""
    ids: Optional[List[str]] = None
    filter_model: Optional[Dict[str, FilterModelEntry]] = None
    quick_search: Optional[str] = None
