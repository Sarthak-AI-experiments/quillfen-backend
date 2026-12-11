"""Role dashboard endpoints (M7).

All figures are computed from activities + state_transitions only (see
services/dashboards). Scope: LEAD_GEN/BDM see their own numbers by default;
passing owner_id requires team/all visibility on dashboards.
"""
from typing import Optional
from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.permissions import require, has_permission
from app.services import dashboards as dash

router = APIRouter(prefix="/dashboards", tags=["Dashboards"])


def _resolve_owner(current: dict, db: Session, owner_id: Optional[str]) -> Optional[str]:
    """Default to the caller's own numbers. To view someone else's (or the whole
    team's = owner_id None with team/all scope) the caller needs >= team scope."""
    if owner_id == "me" or owner_id is None:
        # None means "all" only if the caller can see all; otherwise self.
        if owner_id is None and has_permission(db, current["id"], "dashboards", "view", "team"):
            return None
        return current["id"]
    # explicit other owner — needs team/all
    if not has_permission(db, current["id"], "dashboards", "view", "team"):
        raise HTTPException(status_code=403, detail="Need team scope to view others' dashboards")
    return owner_id


@router.get("/lead-gen")
def lead_gen(
    owner_id: Optional[str] = Query(None),
    days: int = Query(7, ge=1, le=90),
    db: Session = Depends(get_db),
    current: dict = Depends(require("dashboards", "view")),
):
    return dash.lead_gen_view(db, owner_id=_resolve_owner(current, db, owner_id), days=days)


@router.get("/bdm")
def bdm(
    owner_id: Optional[str] = Query(None),
    days: int = Query(7, ge=1, le=90),
    db: Session = Depends(get_db),
    current: dict = Depends(require("dashboards", "view")),
):
    return dash.bdm_view(db, owner_id=_resolve_owner(current, db, owner_id), days=days)


@router.get("/bd-head")
def bd_head(
    days: int = Query(30, ge=1, le=180),
    db: Session = Depends(get_db),
    # The org-wide view requires all-scope visibility (BD_HEAD / ADMIN).
    current: dict = Depends(require("dashboards", "view", min_scope="all")),
):
    return dash.bd_head_view(db, days=days)
