from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime


TicketCategory = Literal[
    "finance", "salary", "reimbursement", "health", "documents",
    "hr_support", "technical_support", "client_concern", "operations", "other",
]
TicketPriority = Literal["low", "medium", "high", "critical"]
TicketStatus = Literal["open", "closed"]
TicketCommentKind = Literal[
    "comment", "status_change", "priority_change", "assignment", "closure",
]


class Attachment(BaseModel):
    s3_key: str
    filename: str
    content_type: Optional[str] = None
    size: Optional[int] = None


MAX_ATTACHMENTS_PER_TICKET = 10


class TicketCreate(BaseModel):
    category: TicketCategory
    priority: TicketPriority = "medium"
    subject: str = Field(min_length=1, max_length=240)
    description: str = Field(min_length=1)
    department: Optional[str] = Field(default=None, max_length=120)
    attachments: List[Attachment] = Field(default_factory=list, max_length=MAX_ATTACHMENTS_PER_TICKET)


class TicketUpdate(BaseModel):
    """Fields the assignee/admin may change on an open ticket."""
    priority: Optional[TicketPriority] = None
    assignee_id: Optional[str] = None
    department: Optional[str] = None


class TicketClose(BaseModel):
    closure_remarks: str = Field(min_length=1)


class TicketCommentCreate(BaseModel):
    body: str = Field(min_length=1)


class TicketCommentOut(BaseModel):
    id: str
    ticket_id: str
    author_id: Optional[str] = None
    author_name: Optional[str] = None
    kind: TicketCommentKind
    body: Optional[str] = None
    meta: Dict[str, Any] = {}
    created_at: datetime


class TicketOut(BaseModel):
    id: str
    ticket_code: str
    created_by_id: Optional[str] = None
    created_by_name: Optional[str] = None
    assignee_id: Optional[str] = None
    assignee_name: Optional[str] = None
    reporting_manager_id: Optional[str] = None
    reporting_manager_name: Optional[str] = None
    department: Optional[str] = None
    category: TicketCategory
    priority: TicketPriority
    status: TicketStatus
    subject: str
    description: str
    attachments: List[Attachment] = []
    closure_remarks: Optional[str] = None
    closed_by_id: Optional[str] = None
    closed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class TicketDetailOut(TicketOut):
    comments: List[TicketCommentOut] = []


class TicketListRequest(BaseModel):
    status: Optional[TicketStatus] = None
    category: Optional[TicketCategory] = None
    priority: Optional[TicketPriority] = None
    assignee_id: Optional[str] = None
    mine_only: bool = False        # only tickets I created
    assigned_to_me: bool = False   # only tickets where I'm the assignee
    search: Optional[str] = None   # matches ticket_code, subject, description
    page: int = 1
    page_size: int = Field(default=25, ge=1, le=200)


class TicketListOut(BaseModel):
    items: List[TicketOut]
    total: int
    page: int
    page_size: int


# ─── Routing config ──────────────────────────────────────────────────────
class CategoryRoute(BaseModel):
    handler_user_id: Optional[str] = None
    recipients: List[str] = []


class TicketRoutingConfigOut(BaseModel):
    categories: Dict[str, CategoryRoute] = {}
    management_recipients: List[str] = []


class TicketRoutingConfigUpdate(BaseModel):
    categories: Optional[Dict[str, CategoryRoute]] = None
    management_recipients: Optional[List[str]] = None
