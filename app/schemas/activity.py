from pydantic import BaseModel
from typing import Optional, Any, Dict
from datetime import datetime


class ActivityOut(BaseModel):
    id: str
    entity_type: str
    entity_id: str
    action: str
    actor_id: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None
    created_at: datetime
