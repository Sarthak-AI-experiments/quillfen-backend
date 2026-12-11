from datetime import datetime
from typing import Optional, Literal, List
from pydantic import BaseModel, Field


CommentEntityType = Literal["lead", "task", "interview", "jd"]


CommentKind = Literal["note", "question", "feedback"]


class CommentCreate(BaseModel):
    body: str = Field(min_length=1, max_length=5000)
    kind: CommentKind = "note"
    # Optional candidate this post is about (JD discussions only).
    subject_candidate_id: Optional[str] = None


class CommentUpdate(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


class CommentAttachment(BaseModel):
    id: str
    name: str
    content_type: Optional[str] = None
    size_bytes: Optional[int] = None


class CommentOut(BaseModel):
    id: str
    entity_type: str
    entity_id: str
    author_id: Optional[str] = None
    body: str
    kind: str = "note"
    subject_candidate_id: Optional[str] = None
    subject_candidate_name: Optional[str] = None
    attachments: List[CommentAttachment] = []
    created_at: datetime
    updated_at: datetime


class CommentListResponse(BaseModel):
    rows: List[CommentOut]
    total: int
