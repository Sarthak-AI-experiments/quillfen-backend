from typing import List, Optional
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.services.search import search

router = APIRouter(prefix="/search", tags=["Search"])


@router.get("")
def global_search(
    q: str = Query(..., min_length=1),
    limit: int = Query(8, ge=1, le=25),
    kinds: Optional[List[str]] = Query(None),
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    return search(db, q=q, user_id=current["id"], limit_per_kind=limit, kinds=kinds)
