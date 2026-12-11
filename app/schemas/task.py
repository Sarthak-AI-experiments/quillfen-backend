from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime

from app.schemas.lead import FilterModelEntry, SortModelEntry


TaskStatus = Literal["todo", "in_progress", "blocked", "done", "cancelled"]
TaskPriority = Literal["low", "normal", "high", "urgent"]
TaskEntityType = Literal["lead", "company", "candidate"]


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: Optional[str] = None
    status: TaskStatus = "todo"
    priority: TaskPriority = "normal"
    due_at: Optional[datetime] = None
    assignee_id: Optional[str] = None
    entity_type: Optional[TaskEntityType] = None
    entity_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class TaskUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=300)
    description: Optional[str] = None
    status: Optional[TaskStatus] = None
    priority: Optional[TaskPriority] = None
    due_at: Optional[datetime] = None
    assignee_id: Optional[str] = None
    entity_type: Optional[TaskEntityType] = None
    entity_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None
    # M5 next-action invariant: allow completing a live lead/opp's last open task
    # without queueing a follow-up (caller explicitly acknowledged).
    force_complete: bool = False


class TaskOut(BaseModel):
    id: str
    title: str
    description: Optional[str] = None
    status: str
    priority: str
    due_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    assignee_id: Optional[str] = None
    originator_id: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime


class TaskListRequest(BaseModel):
    start_row: int = 0
    end_row: int = 100
    sort_model: List[SortModelEntry] = []
    filter_model: Dict[str, FilterModelEntry] = {}
    quick_search: Optional[str] = None
    entity_type: Optional[TaskEntityType] = None
    entity_id: Optional[str] = None
    assignee_id: Optional[str] = None  # "me" for self
    originator_id: Optional[str] = None  # "me" for tasks I created
    delegated: bool = False              # tasks I created but assigned to someone else
    only_open: bool = False  # exclude done|cancelled


class TaskListResponse(BaseModel):
    rows: List[TaskOut]
    total: int


class TaskBulkUpdateItem(BaseModel):
    id: str
    patch: TaskUpdate


class TaskBulkUpdateRequest(BaseModel):
    """Either per-row `items` OR `filter_model` + `patch`."""
    items: Optional[List[TaskBulkUpdateItem]] = None
    filter_model: Optional[Dict[str, FilterModelEntry]] = None
    quick_search: Optional[str] = None
    patch: Optional[TaskUpdate] = None
