from pydantic import BaseModel, field_validator, EmailStr, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime

from app.schemas.lead import FilterModelEntry, SortModelEntry  # reuse


CompanyType = Literal["vendor", "client"]
CompanyStatus = Literal["active", "inactive", "prospect"]
CompanyPriority = Literal["A", "B", "C"]
ContactLevel = Literal["L1", "L2", "L3"]
AccountSegment = Literal["MNC", "GCC", "Enterprise", "MidMarket"]
RoleInDeal = Literal["decision_maker", "influencer", "gatekeeper"]


class CompanyContactIn(BaseModel):
    level: ContactLevel
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    title: Optional[str] = None


class CompanyContactOut(CompanyContactIn):
    id: str


# ── Sales contacts (M2) — level-less contacts on company_contacts ───────────

class SalesContactCreate(BaseModel):
    company_id: str
    full_name: str = Field(min_length=1, max_length=200)
    designation: str = Field(min_length=1, max_length=200)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    linkedin_url: Optional[str] = Field(default=None, max_length=400)
    timezone: Optional[str] = Field(default=None, max_length=64)  # IANA tz
    role_in_deal: Optional[RoleInDeal] = None


class SalesContactUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    designation: Optional[str] = Field(default=None, min_length=1, max_length=200)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    linkedin_url: Optional[str] = Field(default=None, max_length=400)
    timezone: Optional[str] = Field(default=None, max_length=64)
    role_in_deal: Optional[RoleInDeal] = None


class SalesContactOut(BaseModel):
    id: str
    company_id: str
    full_name: Optional[str] = None
    designation: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    linkedin_url: Optional[str] = None
    timezone: Optional[str] = None
    role_in_deal: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class CompanyCreate(BaseModel):
    company_type: CompanyType
    name: str = Field(min_length=1, max_length=200)
    website: Optional[str] = Field(default=None, max_length=400)
    # Account (sales) fields.
    industry: Optional[str] = Field(default=None, max_length=120)
    segment: Optional[AccountSegment] = None
    hq_location: Optional[str] = Field(default=None, max_length=200)
    primary_email: Optional[EmailStr] = None
    primary_phone: Optional[str] = Field(default=None, max_length=40)
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    status: CompanyStatus = "active"
    notes: Optional[str] = None
    tags: Optional[List[str]] = None
    owner_id: Optional[str] = None
    # Vendor profile
    spoc_name: Optional[str] = None
    spoc_email: Optional[str] = None
    spoc_phone: Optional[str] = None
    linkedin_url: Optional[str] = None
    priority: Optional[CompanyPriority] = None
    vendor_type: Optional[str] = None          # 'staffing' | 'recruitment' | 'both'
    payment_terms_days: Optional[int] = None   # invoice window; 45 is the norm
    commission_value: Optional[float] = None   # percent OR flat amount
    commission_unit: Optional[str] = None      # 'percent' | 'amount'
    # Analyser HTML template used for this client's resumes.
    resume_template_code: Optional[str] = None
    contacts: Optional[List[CompanyContactIn]] = None
    custom_fields: Optional[Dict[str, Any]] = None


class CompanyUpdate(BaseModel):
    # An autosaving form sends "" for a touched-then-cleared input; EmailStr
    # rejects "" with 422, which killed the WHOLE patch — the drawer's
    # autosave died for every field the moment the email input was emptied.
    # Empty string means "clear it", same as null.
    @field_validator("primary_email", mode="before")
    @classmethod
    def _empty_email_is_none(cls, v):
        return None if v == "" else v

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    website: Optional[str] = Field(default=None, max_length=400)
    industry: Optional[str] = Field(default=None, max_length=120)
    segment: Optional[AccountSegment] = None
    hq_location: Optional[str] = Field(default=None, max_length=200)
    primary_email: Optional[EmailStr] = None
    primary_phone: Optional[str] = Field(default=None, max_length=40)
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    status: Optional[CompanyStatus] = None
    notes: Optional[str] = None
    tags: Optional[List[str]] = None
    owner_id: Optional[str] = None
    spoc_name: Optional[str] = None
    spoc_email: Optional[str] = None
    spoc_phone: Optional[str] = None
    linkedin_url: Optional[str] = None
    priority: Optional[CompanyPriority] = None
    vendor_type: Optional[str] = None          # 'staffing' | 'recruitment' | 'both'
    payment_terms_days: Optional[int] = None   # invoice window; 45 is the norm
    commission_value: Optional[float] = None   # percent OR flat amount
    commission_unit: Optional[str] = None      # 'percent' | 'amount'
    resume_template_code: Optional[str] = None
    # When provided, replaces the full L1-L3 contact set for this company.
    contacts: Optional[List[CompanyContactIn]] = None
    custom_fields: Optional[Dict[str, Any]] = None


class CompanyOut(BaseModel):
    id: str
    company_type: str
    name: str
    website: Optional[str] = None
    industry: Optional[str] = None
    segment: Optional[str] = None
    hq_location: Optional[str] = None
    primary_email: Optional[str] = None
    primary_phone: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    status: str
    notes: Optional[str] = None
    tags: Optional[List[str]] = None
    owner_id: Optional[str] = None
    created_by: Optional[str] = None
    spoc_name: Optional[str] = None
    spoc_email: Optional[str] = None
    spoc_phone: Optional[str] = None
    linkedin_url: Optional[str] = None
    priority: Optional[str] = None
    vendor_type: Optional[str] = None          # 'staffing' | 'recruitment' | 'both'
    payment_terms_days: Optional[int] = None   # invoice window; 45 is the norm
    commission_value: Optional[float] = None   # percent OR flat amount
    commission_unit: Optional[str] = None      # 'percent' | 'amount'
    resume_template_code: Optional[str] = None
    contacts: List[CompanyContactOut] = []
    custom_fields: Dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime


class CompanyListRequest(BaseModel):
    company_type: CompanyType
    start_row: int = 0
    end_row: int = 100
    sort_model: List[SortModelEntry] = []
    filter_model: Dict[str, FilterModelEntry] = {}
    quick_search: Optional[str] = None


class CompanyListResponse(BaseModel):
    rows: List[CompanyOut]
    total: int


class CompanyBulkUpdateItem(BaseModel):
    id: str
    patch: CompanyUpdate


class CompanyBulkUpdateRequest(BaseModel):
    """Either per-row `items` OR `filter_model` + `patch` (filter mode requires company_type)."""
    items: Optional[List[CompanyBulkUpdateItem]] = None
    company_type: Optional[CompanyType] = None
    filter_model: Optional[Dict[str, FilterModelEntry]] = None
    quick_search: Optional[str] = None
    patch: Optional[CompanyUpdate] = None


def entity_type_for(company_type: str) -> str:
    return f"company_{company_type}"


# ── Account 360 (M2) ────────────────────────────────────────────────────────

class Account360Counts(BaseModel):
    active_deployments: int = 0
    contacts: int
    leads: int
    opportunities: int
    activities: int
    documents: int


class Account360Response(BaseModel):
    """Aggregated account view. Child collections use the loose Any shape so this
    one endpoint can serve the tabbed 360 UI without N round-trips."""
    account: CompanyOut
    contacts: List[SalesContactOut] = []
    leads: List[Dict[str, Any]] = []
    opportunities: List[Dict[str, Any]] = []
    activities: List[Dict[str, Any]] = []
    documents: List[Dict[str, Any]] = []
    counts: Account360Counts
