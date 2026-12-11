from pydantic import BaseModel, EmailStr, Field
from typing import Optional, List, Literal
from datetime import datetime


MeetingStatus = Literal["scheduled", "completed", "cancelled"]
EntityType = Literal["lead", "company", "candidate"]


class MeetingCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    location: Optional[str] = None
    start_at: datetime
    end_at: datetime
    status: MeetingStatus = "scheduled"
    attendee_user_ids: Optional[List[str]] = None
    attendee_emails: Optional[List[EmailStr]] = None
    entity_type: Optional[EntityType] = None
    entity_id: Optional[str] = None
    notes: Optional[str] = None


class MeetingUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    location: Optional[str] = None
    start_at: Optional[datetime] = None
    end_at: Optional[datetime] = None
    status: Optional[MeetingStatus] = None
    attendee_user_ids: Optional[List[str]] = None
    attendee_emails: Optional[List[EmailStr]] = None
    entity_type: Optional[EntityType] = None
    entity_id: Optional[str] = None
    notes: Optional[str] = None


class MeetingOut(BaseModel):
    id: str
    title: str
    description: Optional[str] = None
    location: Optional[str] = None
    start_at: datetime
    end_at: datetime
    status: str
    organizer_id: str
    attendee_user_ids: Optional[List[str]] = None
    attendee_emails: Optional[List[str]] = None
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    notes: Optional[str] = None
    gcal_event_id: Optional[str] = None
    gcal_html_link: Optional[str] = None
    meet_link: Optional[str] = None
    is_external: bool = False
    external_organizer_email: Optional[str] = None
    created_at: datetime
    updated_at: datetime
