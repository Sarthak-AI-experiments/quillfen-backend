from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import date, datetime


ProjectStatus = Literal["active", "on_hold", "completed", "archived"]
ProjectMemberRole = Literal["member", "lead"]


class ProjectBase(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    client_company_id: Optional[str] = None
    resource_manager_id: Optional[str] = None
    status: ProjectStatus = "active"
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    billable: bool = True
    default_hourly_rate: Optional[float] = None
    color: Optional[str] = None


class ProjectCreate(ProjectBase):
    custom_fields: Optional[Dict[str, Any]] = None


class ProjectUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    client_company_id: Optional[str] = None
    resource_manager_id: Optional[str] = None
    status: Optional[ProjectStatus] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    billable: Optional[bool] = None
    default_hourly_rate: Optional[float] = None
    color: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class ProjectOut(ProjectBase):
    id: str
    custom_fields: Dict[str, Any] = {}
    # Filled by the list endpoint (single grouped query); 0 elsewhere.
    member_count: int = 0
    created_at: datetime
    updated_at: datetime


class ProjectMemberAdd(BaseModel):
    user_id: str
    role: ProjectMemberRole = "member"
    allocation_pct: Optional[float] = Field(default=None, ge=0, le=100)


class ProjectMemberOut(BaseModel):
    id: str
    project_id: str
    user_id: str
    role: str
    allocation_pct: Optional[float] = None
    assigned_at: datetime
    assigned_by_id: Optional[str] = None
