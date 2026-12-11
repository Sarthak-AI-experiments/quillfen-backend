from pydantic import BaseModel, Field
from typing import Optional, List, Literal
from datetime import datetime


TemplateKind = Literal["email", "call_script"]
TemplateStatus = Literal["draft", "approved", "archived"]


class TemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: TemplateKind = "email"
    subject: Optional[str] = None
    body: str = ""


class TemplateUpdate(BaseModel):
    """Edits create a NEW version (handled in the router). All optional."""
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    subject: Optional[str] = None
    body: Optional[str] = None


class TemplateOut(BaseModel):
    id: str
    name: str
    kind: str
    version: int
    family_id: str
    status: str
    subject: Optional[str] = None
    body: str
    created_by: Optional[str] = None
    approved_by: Optional[str] = None
    approved_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class TemplateRenderRequest(BaseModel):
    lead_id: str
    opening_line: Optional[str] = None


class TemplateRenderResponse(BaseModel):
    subject: Optional[str] = None
    body: str
    unresolved_tokens: List[str] = []


class TemplateReplyRateOut(BaseModel):
    template_id: str
    sends: int
    replies: int
    reply_rate: float
    flagged: bool
