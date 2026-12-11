"""Opportunity schemas (stored in the reshaped `conversions` table).

The legacy event-log "Conversion" shape (conversion_type/value/occurred_at) has
been replaced by the stateful Opportunity deal record. Schema names keep the
`Conversion*` prefix for endpoint/back-compat continuity; the canonical
`Opportunity*` aliases are exported alongside.
"""
from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, date
from decimal import Decimal


OpportunityState = Literal[
    "MEETING_SCHEDULED", "PROPOSAL_SENT", "NEGOTIATION",
    "CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED",
]
EngagementModel = Literal["onsite", "remote", "hybrid"]
LossReason = Literal[
    "price", "timing", "competitor", "no_budget",
    "no_decision", "lost_to_internal", "other",
]


class OpportunityCreate(BaseModel):
    """Create an opportunity by converting a lead (lead_id required, 1:1)."""
    lead_id: str
    account_id: Optional[str] = None
    requirement_summary: Optional[str] = None
    roles_required: Optional[Any] = None
    engagement_model: Optional[EngagementModel] = None
    estimated_value: Optional[Decimal] = Field(default=None, ge=0)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    expected_close_date: Optional[date] = None
    notes: Optional[str] = None
    cadence_enrollment_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class OpportunityUpdate(BaseModel):
    account_id: Optional[str] = None
    requirement_summary: Optional[str] = None
    roles_required: Optional[Any] = None
    engagement_model: Optional[EngagementModel] = None
    estimated_value: Optional[Decimal] = Field(default=None, ge=0)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    expected_close_date: Optional[date] = None
    notes: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None
    # `state` advances via the transition endpoint, not this patch.


class OpportunityTransitionRequest(BaseModel):
    to_state: OpportunityState
    reason: Optional[str] = None
    loss_reason: Optional[LossReason] = None       # required for CLOSED_LOST
    requirement_summary: Optional[str] = None       # required before PROPOSAL_SENT


class OpportunityOut(BaseModel):
    id: str
    lead_id: str
    account_id: Optional[str] = None
    state: str
    requirement_summary: Optional[str] = None
    roles_required: Optional[Any] = None
    engagement_model: Optional[str] = None
    estimated_value: Optional[Decimal] = None
    currency: Optional[str] = None
    probability: int
    expected_close_date: Optional[date] = None
    loss_reason: Optional[str] = None
    notes: Optional[str] = None
    cadence_enrollment_id: Optional[str] = None
    converted_by: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime


# Back-compat aliases (endpoints/imports still reference the Conversion* names).
ConversionCreate = OpportunityCreate
ConversionOut = OpportunityOut
