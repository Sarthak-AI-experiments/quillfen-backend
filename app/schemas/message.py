from pydantic import BaseModel, EmailStr, Field
from typing import Optional, List, Literal
from datetime import datetime


EntityType = Literal["lead", "company", "candidate"]


class AttachmentRef(BaseModel):
    s3_key: str
    name: str
    content_type: Optional[str] = None
    size_bytes: Optional[int] = None


class SendMessageRequest(BaseModel):
    to: List[EmailStr] = Field(min_length=1)
    cc: Optional[List[EmailStr]] = None
    bcc: Optional[List[EmailStr]] = None
    subject: str = Field(min_length=1, max_length=500)
    body_text: Optional[str] = None
    body_html: Optional[str] = None
    in_reply_to: Optional[str] = None
    thread_id: Optional[str] = None
    entity_type: Optional[EntityType] = None
    entity_id: Optional[str] = None
    attachments: Optional[List[AttachmentRef]] = None


class AttachmentOut(BaseModel):
    id: str
    name: str
    content_type: Optional[str] = None
    size_bytes: Optional[int] = None
    cached: bool


class MessageOut(BaseModel):
    id: str
    gmail_message_id: str
    gmail_thread_id: Optional[str] = None
    direction: str
    from_address: Optional[str] = None
    to_addresses: Optional[List[str]] = None
    cc_addresses: Optional[List[str]] = None
    bcc_addresses: Optional[List[str]] = None
    subject: Optional[str] = None
    snippet: Optional[str] = None
    body_text: Optional[str] = None
    body_html: Optional[str] = None
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    sent_at: Optional[datetime] = None
    received_at: Optional[datetime] = None
    created_at: datetime
    attachments: List[AttachmentOut] = []
