from pydantic import BaseModel, Field
from typing import Optional, Literal
from datetime import datetime


EntityType = Literal["lead", "company", "candidate", "interview", "jd"]


class PresignRequest(BaseModel):
    entity_type: EntityType
    entity_id: str
    filename: str = Field(min_length=1, max_length=300)
    content_type: Optional[str] = None


class PresignResponse(BaseModel):
    upload_url: str
    s3_key: str
    headers: dict


class DocumentRegister(BaseModel):
    entity_type: EntityType
    entity_id: str
    comment_id: Optional[str] = None
    name: str = Field(min_length=1, max_length=300)
    s3_key: str
    content_type: Optional[str] = None
    size_bytes: Optional[int] = None


class DocumentOut(BaseModel):
    id: str
    entity_type: str
    entity_id: str
    comment_id: Optional[str] = None
    name: str
    s3_key: str
    content_type: Optional[str] = None
    size_bytes: Optional[int] = None
    uploaded_by: Optional[str] = None
    created_at: datetime


class DownloadUrlResponse(BaseModel):
    url: str
