from datetime import datetime, timezone
from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from app.auth.jwt import get_current_user
from app.models.notification import Notification
from app.models.user import User

router = APIRouter(prefix="/notifications", tags=["Notifications"])

from app.services.notification_registry import REGISTRY

# Groups shown on the preferences page, keyed by registry module.
_GROUP_LABELS = {
    "timesheets": "Timesheets", "leaves": "Leave", "leads": "Leads",
    "jds": "Job descriptions", "tasks": "Tasks", "meetings": "Meetings",
    "lms": "Learning", "onboarding": "Onboarding", "reports": "Reports",
    "tickets": "Tickets", "mocks": "Mock interviews", "screener": "AI Screener", "vendors": "Vendors",
}
# Kinds a user never receives on their own account (external/system mail).
_PREFS_EXCLUDED = {
    "email_health_summary", "user_invite", "onboarding_invite",
    "candidate_rejection", "ticket_created", "ticket_closed",
    "mock_scheduled", "mock_panel_invite", "mock_feedback",
    # Retired — still registered so old notifications keep their wording, but
    # there is nothing to tune on a kind that is never sent again.
    "vendor_agreement_signed",
}

# Derived from the notification registry — the single source of truth.
NOTIFICATION_KIND_CATALOGUE: list[dict] = [
    {"kind": kd.kind, "group": _GROUP_LABELS.get(kd.module, kd.module.title()), "label": kd.label}
    for kd in REGISTRY.values()
    if kd.kind not in _PREFS_EXCLUDED
]



class PrefValue(BaseModel):
    in_app: bool = True
    email: bool = True
    # "instant" | "digest" | "off" — richer email channel control. Kept in
    # sync with the boolean: off => email False, otherwise email True.
    email_mode: Optional[str] = None


class PrefsOut(BaseModel):
    catalogue: list[dict]
    prefs: Dict[str, PrefValue]


class PrefsPatch(BaseModel):
    prefs: Dict[str, PrefValue]


class NotificationOut(BaseModel):
    id: str
    kind: str
    title: str
    body: Optional[str] = None
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    payload: Optional[dict] = None
    read_at: Optional[datetime] = None
    created_at: datetime


@router.get("", response_model=List[NotificationOut])
def list_(
    only_unread: bool = Query(False),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    q = db.query(Notification).filter(Notification.user_id == current["id"])
    if only_unread:
        q = q.filter(Notification.read_at.is_(None))
    rows = q.order_by(Notification.created_at.desc()).limit(limit).all()
    return [
        NotificationOut(
            id=r.id, kind=r.kind, title=r.title, body=r.body,
            entity_type=r.entity_type, entity_id=r.entity_id,
            payload=r.payload, read_at=r.read_at, created_at=r.created_at,
        ) for r in rows
    ]


@router.get("/unread-count")
def unread_count(
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    n = db.query(Notification).filter(
        Notification.user_id == current["id"], Notification.read_at.is_(None),
    ).count()
    return {"count": n}


@router.post("/mark-read")
def mark_read(
    ids: list[str] | None = None,
    all_: bool = Query(False, alias="all"),
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    q = db.query(Notification).filter(Notification.user_id == current["id"])
    if not all_:
        if not ids:
            raise HTTPException(status_code=400, detail="ids required unless all=true")
        q = q.filter(Notification.id.in_(ids))
    q.filter(Notification.read_at.is_(None)).update(
        {"read_at": datetime.now(timezone.utc)}, synchronize_session=False,
    )
    db.commit()
    return {"ok": True}


@router.get("/preferences", response_model=PrefsOut)
def get_preferences(
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    user = db.query(User).filter(User.id == current["id"]).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    stored = user.notification_prefs or {}
    # For every catalogue kind, surface the user's pref (default True/True).
    out: dict[str, PrefValue] = {}
    for entry in NOTIFICATION_KIND_CATALOGUE:
        k = entry["kind"]
        v = stored.get(k) or {}
        email_on = bool(v.get("email", True))
        mode = v.get("email_mode")
        if mode not in ("instant", "digest", "off"):
            mode = "off" if not email_on else "instant"
        out[k] = PrefValue(in_app=bool(v.get("in_app", True)), email=email_on, email_mode=mode)
    return PrefsOut(catalogue=NOTIFICATION_KIND_CATALOGUE, prefs=out)


@router.patch("/preferences", response_model=PrefsOut)
def update_preferences(
    data: PrefsPatch,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    user = db.query(User).filter(User.id == current["id"]).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    stored = dict(user.notification_prefs or {})
    valid_kinds = {e["kind"] for e in NOTIFICATION_KIND_CATALOGUE}
    for kind, val in data.prefs.items():
        if kind not in valid_kinds:
            continue  # silently ignore unknown kinds so older clients are safe
        mode = val.email_mode if val.email_mode in ("instant", "digest", "off") else None
        if mode is None:
            mode = "off" if not val.email else "instant"
        stored[kind] = {
            "in_app": bool(val.in_app),
            "email": mode != "off",
            "email_mode": mode,
        }
    user.notification_prefs = stored
    flag_modified(user, "notification_prefs")
    db.commit()
    return get_preferences(db=db, current=current)
