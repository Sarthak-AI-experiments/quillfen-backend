"""Presence — crossings in, evidence out (brief §5.2–§5.4).

Employee endpoints are scoped to the caller (T-20); the manager day-detail
uses the same `leaves` team scope as /attendance-days/day-detail, plus a check
that the person is actually inside that scope.
"""
from datetime import date, datetime
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth.jwt import require_admin, require_non_candidate
from app.auth.permissions import require
from app.database import get_db
from app.routers.careers import RateLimiter
from app.services import presence as svc

router = APIRouter(prefix="/presence", tags=["Presence"])

# 60 requests per user per hour (brief §5.2): generous for 2–6 events a day,
# tight enough to bound a runaway client. In-process, like the careers limiter.
EVENTS_LIMITER = RateLimiter(limit=svc.RATE_LIMIT_PER_HOUR, window_sec=3600)


def _parse_month(month: Optional[str]) -> date:
    if not month:
        return date.today().replace(day=1)
    try:
        return datetime.strptime(month, "%Y-%m").date().replace(day=1)
    except ValueError:
        raise HTTPException(status_code=400, detail="month must be YYYY-MM")


@router.post("/events")
def post_events(
    body: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    """GF-10. 200 with per-event outcomes — including all-rejected. The body
    is validated per event, never as a whole: one bad row cannot fail the
    batch (brief: "the single most important detail in the API")."""
    events = body.get("events")
    if not isinstance(events, list):
        raise HTTPException(status_code=422, detail="Body must be {\"events\": [...]}")
    if len(events) > svc.MAX_BATCH:
        raise HTTPException(
            status_code=413,
            detail=f"Batch of {len(events)} events exceeds the {svc.MAX_BATCH}-event limit — split it and retry.",
        )
    if not EVENTS_LIMITER.allow(current["id"]):
        raise HTTPException(status_code=429, detail="Too many uploads — at most 60 batches per hour.")
    try:
        return svc.ingest_events(db, current["id"], events)
    except svc.UnauthorizedFences as e:
        raise HTTPException(status_code=403, detail={
            "message": "geofence_id not among your own fences — refresh GET /geofences/mine and drop these events",
            "event_ids": e.event_ids,
        })


@router.get("/me")
def my_presence(
    month: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view")),
):
    """The caller's own rollup, shaped like /attendance-days/me."""
    return svc.my_month(db, current["id"], _parse_month(month))


def _check_in_scope(db: Session, viewer_id: str, user_id: str) -> None:
    visible = svc.visible_user_ids(db, viewer_id)
    if visible is not None and user_id not in visible:
        raise HTTPException(status_code=403, detail="Outside your team scope")


@router.get("/day-detail")
def presence_day_detail(
    user_id: str,
    day: date,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view", min_scope="team")),
):
    """Manager view: every crossing behind one day and why confidence reads
    the way it does (brief §5.4)."""
    _check_in_scope(db, current["id"], user_id)
    return svc.day_detail(db, user_id, day)


@router.get("/team-month")
def presence_team_month(
    month: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view", min_scope="team")),
):
    """Confidence + GF-14 flag codes per person-day, for markers on the grid."""
    return svc.team_month(db, _parse_month(month), svc.visible_user_ids(db, current["id"]))


@router.post("/rebuild")
def rebuild(
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    """Drop-and-rebuild semantics for the rollup (brief §4.3)."""
    return svc.rebuild_presence_days(db)


@router.post("/retention/run")
def run_retention(
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    """GF-17 — the same purge the nightly beat task runs."""
    return svc.purge_expired_events(db)


@router.get("/export")
def export_user(
    user_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    """§9.2 data-subject request: both tables for one person."""
    return svc.export_user(db, user_id)
