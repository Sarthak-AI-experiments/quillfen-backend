from pydantic import BaseModel, Field
from typing import Optional, Dict, Any
from datetime import datetime


class SavedViewCreate(BaseModel):
    entity_type: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    config: Dict[str, Any]
    is_default: bool = False
    is_shared: bool = False


class SavedViewUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    config: Optional[Dict[str, Any]] = None
    is_default: Optional[bool] = None
    is_shared: Optional[bool] = None


class SavedViewOut(BaseModel):
    id: str
    user_id: str
    entity_type: str
    name: str
    config: Dict[str, Any]
    is_default: bool
    is_shared: bool
    created_at: datetime
    updated_at: datetime
