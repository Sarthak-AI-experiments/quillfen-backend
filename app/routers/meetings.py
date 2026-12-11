from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import require, get_scope
from app.models.meeting import Meeting
from app.services.calendar import push_meeting, sync_user_calendar, start_calendar_watch
from app.services.activity import log as log_activity
from app.services.notifications import notify
from app.config import get_settings
from app.schemas.meeting import MeetingCreate, MeetingUpdate, MeetingOut

router = APIRouter(prefix="/meetings", tags=["Meetings"])
settings = get_settings()


def _can_act_on_meeting(db: Session, user_id: str, m: Meeting, action: str) -> bool:
    """Mirror the list-endpoint scope rule for single-record edit/delete.

    A user with scope 'all' can act on any meeting; 'team' on theirs + reports';
    'own' only when organizer or an attendee. Anything else: no.
    """
    scope = get_scope(db, user_id, "meetings", action)
    if scope == "all":
        return True
    is_attendee = bool(m.attendee_user_ids) and user_id in (m.attendee_user_ids or [])
    if scope == "own":
        return m.organizer_id == user_id or is_attendee
    if scope == "team":
        from app.models.user import User
        from sqlalchemy import or_ as _or
        report_ids = {
            u.id for u in db.query(User.id).filter(
                _or(User.manager_id == user_id, User.secondary_manager_id == user_id)
            ).all()
        }
        return m.organizer_id == user_id or m.organizer_id in report_ids or is_attendee
    return False


def _to_out(m: Meeting) -> MeetingOut:
    return MeetingOut(
        id=m.id,
        title=m.title,
        description=m.description,
        location=m.location,
        start_at=m.start_at,
        end_at=m.end_at,
        status=m.status,
        organizer_id=m.organizer_id,
        attendee_user_ids=m.attendee_user_ids,
        attendee_emails=m.attendee_emails,
        entity_type=m.entity_type,
        entity_id=m.entity_id,
        notes=m.notes,
        gcal_event_id=m.gcal_event_id,
        gcal_html_link=m.gcal_html_link,
        meet_link=m.meet_link,
        is_external=m.is_external,
        external_organizer_email=m.external_organizer_email,
        created_at=m.created_at,
        updated_at=m.updated_at,
    )


@router.get("", response_model=List[MeetingOut])
def list_(
    entity_type: Optional[str] = Query(None),
    entity_id: Optional[str] = Query(None),
    organizer_id: Optional[str] = Query(None),
    upcoming: bool = Query(False),
    db: Session = Depends(get_db),
    current: dict = Depends(require("meetings", "view")),
):
    from sqlalchemy import or_, cast
    from sqlalchemy.dialects.postgresql import JSONB
    from app.models.user import User

    q = db.query(Meeting).filter(Meeting.deleted_at.is_(None))
    if entity_type and entity_id:
        q = q.filter(Meeting.entity_type == entity_type, Meeting.entity_id == entity_id)
    if organizer_id == "me":
        q = q.filter(Meeting.organizer_id == current["id"])
    elif organizer_id:
        q = q.filter(Meeting.organizer_id == organizer_id)
    if upcoming:
        q = q.filter(Meeting.start_at >= datetime.now(timezone.utc))

    # Scope filter: a user can see a meeting if they organize it OR are an attendee.
    # 'team' extends the organizer side to include direct reports.
    scope = get_scope(db, current["id"], "meetings", "view")
    if scope != "all":
        is_attendee = Meeting.attendee_user_ids.contains(cast([current["id"]], JSONB))
        if scope == "team":
            report_ids = [
                u.id for u in db.query(User.id).filter(
                    or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
                ).all()
            ]
            allowed_organizers = [current["id"], *report_ids]
            q = q.filter(or_(Meeting.organizer_id.in_(allowed_organizers), is_attendee))
        elif scope == "own":
            q = q.filter(or_(Meeting.organizer_id == current["id"], is_attendee))
        else:  # 'none' — but require() already 403'd, so this is defensive
            q = q.filter(Meeting.id.is_(None))

    rows = q.order_by(Meeting.start_at.asc()).limit(500).all()
    return [_to_out(r) for r in rows]


@router.post("", response_model=MeetingOut)
def create_meeting(
    body: MeetingCreate,
    response: Response,
    db: Session = Depends(get_db),
    current: dict = Depends(require("meetings", "create")),
):
    if body.end_at <= body.start_at:
        raise HTTPException(status_code=400, detail="end_at must be after start_at")
    m = Meeting(
        title=body.title,
        description=body.description,
        location=body.location,
        start_at=body.start_at,
        end_at=body.end_at,
        status=body.status,
        organizer_id=current["id"],
        attendee_user_ids=body.attendee_user_ids,
        attendee_emails=body.attendee_emails,
        entity_type=body.entity_type,
        entity_id=body.entity_id,
        notes=body.notes,
    )
    db.add(m)
    db.commit()
    db.refresh(m)
    push_warning: str | None = None
    try:
        push_meeting(db, m)
    except Exception as e:
        # Save the row regardless; client can retry sync.
        push_warning = f"Calendar push failed: {e}"
    if m.entity_type and m.entity_id:
        log_activity(db, entity_type=m.entity_type, entity_id=m.entity_id,
                     action="meeting_scheduled", actor_id=current["id"],
                     payload={"meeting_id": m.id, "title": m.title, "start_at": m.start_at.isoformat()})
    if m.attendee_user_ids:
        notify(
            db, user_ids=m.attendee_user_ids, actor_id=current["id"],
            kind="meeting_invited", title=f"Meeting: {m.title}",
            body=f"{fmt_time_range(m.start_at, m.end_at)}{' · ' + m.location if m.location else ''}",
            entity_type="meeting", entity_id=m.id,
            email_link_path=f"/admin/meetings?id={m.id}",
            email_context={"meeting_title": m.title, "when": fmt_time_range(m.start_at, m.end_at),
                           "organizer_name": person(current.get("name")), "location": m.location or ""},
        )
    if push_warning:
        response.headers["X-Push-Warning"] = push_warning
    return _to_out(m)


@router.patch("/{meeting_id}", response_model=MeetingOut)
def update_meeting(
    meeting_id: str,
    body: MeetingUpdate,
    response: Response,
    db: Session = Depends(get_db),
    current: dict = Depends(require("meetings", "edit")),
):
    m = db.query(Meeting).filter(Meeting.id == meeting_id, Meeting.deleted_at.is_(None)).first()
    if not m:
        raise HTTPException(status_code=404, detail="Meeting not found")
    if not _can_act_on_meeting(db, current["id"], m, "edit"):
        raise HTTPException(status_code=404, detail="Meeting not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(m, k, v)
    if m.end_at <= m.start_at:
        raise HTTPException(status_code=400, detail="end_at must be after start_at")
    db.commit()
    db.refresh(m)
    try:
        push_meeting(db, m)
    except Exception as e:
        response.headers["X-Push-Warning"] = f"Calendar push failed: {e}"
    return _to_out(m)


@router.delete("/{meeting_id}")
def delete_meeting(
    meeting_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("meetings", "delete")),
):
    m = db.query(Meeting).filter(Meeting.id == meeting_id, Meeting.deleted_at.is_(None)).first()
    if not m:
        raise HTTPException(status_code=404, detail="Meeting not found")
    if not _can_act_on_meeting(db, current["id"], m, "delete"):
        raise HTTPException(status_code=404, detail="Meeting not found")
    m.status = "cancelled"
    m.deleted_at = datetime.now(timezone.utc)
    try:
        push_meeting(db, m)
    except Exception:
        pass
    db.commit()
    if m.entity_type and m.entity_id:
        log_activity(db, entity_type=m.entity_type, entity_id=m.entity_id,
                     action="meeting_cancelled", actor_id=current["id"],
                     payload={"meeting_id": m.id, "title": m.title})
    return {"ok": True}


@router.post("/sync")
def sync_now(
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    n = sync_user_calendar(db, current["id"])
    return {"changes": n}


@router.post("/watch/start")
def watch_start(
    callback_base_url: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    base = callback_base_url or settings.api_public_url
    if base.startswith("http://localhost"):
        raise HTTPException(
            status_code=400,
            detail="API_PUBLIC_URL must be a publicly reachable URL (use ngrok in dev)",
        )
    return start_calendar_watch(db, current["id"], base)
