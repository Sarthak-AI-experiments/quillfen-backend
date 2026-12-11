"""Mock interview tracking for bench resources."""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user
from app.models.mock_interview import MockInterview, MOCK_STATUSES
from app.models.user import User
from app.models.candidate import Candidate
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.notification_settings import effective_subject
from app.config import get_settings


log = logging.getLogger(__name__)


router = APIRouter(prefix="/mock-interviews", tags=["Mock Interviews"])


MockStatus = Literal["pending", "completed", "qualified", "needs_improvement", "rejected"]


class MockCreate(BaseModel):
    user_id: Optional[str] = None
    candidate_id: Optional[str] = None
    mock_date: datetime
    mode: Optional[str] = None
    domain_skill: Optional[str] = None
    panel_member_ids: Optional[list[str]] = None

    @model_validator(mode="after")
    def _exactly_one(self):
        if bool(self.user_id) == bool(self.candidate_id):
            raise ValueError("Provide exactly one of user_id or candidate_id")
        return self


class MockUpdate(BaseModel):
    mock_date: Optional[datetime] = None
    mode: Optional[str] = None
    domain_skill: Optional[str] = None
    panel_member_ids: Optional[list[str]] = None
    status: Optional[MockStatus] = None
    score: Optional[float] = Field(default=None, ge=0, le=10)
    panel_feedback: Optional[str] = None
    improvement_areas: Optional[str] = None
    final_recommendation: Optional[str] = None


class MockOut(BaseModel):
    id: str
    user_id: Optional[str]
    candidate_id: Optional[str]
    mock_date: datetime
    mode: Optional[str]
    domain_skill: Optional[str]
    panel_member_ids: Optional[list[str]]
    status: str
    score: Optional[float]
    panel_feedback: Optional[str]
    improvement_areas: Optional[str]
    final_recommendation: Optional[str]
    created_by_id: Optional[str]
    created_at: datetime
    updated_at: datetime


def _subject_contact(db: Session, m: MockInterview) -> tuple[Optional[str], str]:
    """(email, display name) of the mock's subject — a user or a candidate."""
    if m.user_id:
        row = db.query(User.email, User.name).filter(User.id == m.user_id).first()
        return (row[0], row[1] or "there") if row else (None, "there")
    if m.candidate_id:
        row = db.query(Candidate.primary_email, Candidate.full_name).filter(
            Candidate.id == m.candidate_id,
        ).first()
        return (row[0], row[1] or "there") if row else (None, "there")
    return (None, "there")


def _panel_contacts(db: Session, m: MockInterview) -> list[tuple[str, str]]:
    """(email, name) for each interviewer on the panel."""
    ids = [i for i in (m.panel_member_ids or []) if i]
    if not ids:
        return []
    rows = db.query(User.email, User.name).filter(User.id.in_(ids)).all()
    return [(r[0], r[1] or "there") for r in rows if r[0]]


def _fmt_when(m: MockInterview) -> str:
    return m.mock_date.strftime("%A, %d %B %Y at %H:%M") if m.mock_date else "TBD"


MOCK_DURATION_MIN = 60  # calendar block for a mock; the panel can adjust it


def _push_mock_event(db: Session, m: MockInterview) -> None:
    """Real Google Calendar invite for everyone involved — organizer is the
    scheduler's connected Google account; Google mails the standard invite and
    the event carries a Meet link (unless the mock is explicitly in person).
    Best-effort: no connected calendar (or an API error) never blocks the mock."""
    from app.services.calendar import create_event
    if not m.created_by_id or not m.mock_date:
        return
    try:
        subj_email, subj_name = _subject_contact(db, m)
        attendees = [subj_email] + [e for e, _ in _panel_contacts(db, m)]
        attendees = [e for e in attendees if e]
        if not attendees:
            return
        in_person = (m.mode or "").strip().lower() in ("offline", "in-person", "in person", "onsite", "on-site")
        out = create_event(
            db, m.created_by_id,
            summary=f"Mock interview — {subj_name}"
                    + (f" ({m.domain_skill})" if m.domain_skill else ""),
            description=(
                f"Acme One mock interview for {subj_name}."
                + (f"\nDomain: {m.domain_skill}" if m.domain_skill else "")
                + (f"\nMode: {m.mode}" if m.mode else "")
                + "\n\nFeedback goes into Acme One → Resources → Mock Interviews."
            ),
            start=m.mock_date,
            end=m.mock_date + timedelta(minutes=MOCK_DURATION_MIN),
            attendee_emails=attendees,
            request_meet=not in_person,
            request_id=f"mock-{m.id}",
        )
        if out:
            m.gcal_event_id = out["event_id"]
            m.meet_link = out.get("meet_link")
            db.commit()
    except Exception:  # noqa: BLE001
        log.warning("mock calendar invite failed for %s", m.id, exc_info=True)


def _notify_scheduled(db: Session, m: MockInterview) -> None:
    """Email the trainee and every interviewer that a mock has been scheduled."""
    subj_email, subj_name = _subject_contact(db, m)
    panel = _panel_contacts(db, m)
    when = _fmt_when(m)
    panel_names = ", ".join(n for _, n in panel) or "—"
    rows = [
        ("When", when),
        ("Interview panel", panel_names),
        ("Tech stack / domain", m.domain_skill or "—"),
        ("Mode", m.mode or "—"),
    ]
    if m.meet_link:
        rows.append(("Google Meet", m.meet_link))
    link = f"{(get_settings().frontend_url or '').rstrip('/')}/admin/mocks"
    # A candidate subject has no Acme One login — their button must be the
    # Meet link (or nothing), never an /admin deep link they can't open.
    subject_is_candidate = bool(m.candidate_id)
    subj_cta_url = (m.meet_link or None) if subject_is_candidate else link
    subj_cta_label = "Join on Google Meet" if subject_is_candidate else "Open mock interviews"

    if subj_email:
        html, text = render_notification(
            audience="candidate" if subject_is_candidate else "internal",
            kind="mock_scheduled", db=db,
            template_context={"when": when, "panel_names": panel_names},
            heading="Your mock interview is scheduled",
            recipient_name=(subj_name or "").strip().split(" ")[0] or None,
            lead=(f"{panel_names} will be interviewing you. "
                  "A calendar invite is on its way — accept it so the slot is held."
                  if panel else
                  "A calendar invite is on its way — accept it so the slot is held."),
            details=rows,
            preheader=when,
            cta_url=subj_cta_url, cta_label=subj_cta_label,
            note="Treat it like a real interview: quiet room, camera on, and be "
                 "ready two minutes early.",
            note_label="How to show up",
            tone="info", badge="🎤", kind_label="Mock interview",
        )
        _safe_send(db, kind="mock_scheduled", to=subj_email,
                   audience="candidate" if subject_is_candidate else "internal",
                   subject=effective_subject(db, "mock_scheduled", {"when": when, "panel_names": panel_names},
                                     f"Mock interview scheduled — {when}"),
                   html=html, text=text)
    for email, name in panel:
        html, text = render_notification(
            audience="internal",
            kind="mock_panel_invite", db=db,
            template_context={"when": when, "subject_name": subj_name},
            heading=f"You're interviewing {subj_name}",
            recipient_name=(name or "").strip().split(" ")[0] or None,
            lead="You've been assigned as the interviewer for this mock. "
                 "A calendar invite is on its way.",
            details=rows,
            preheader=when,
            cta_url=link, cta_label="Open mock interviews",
            tone="info", badge="🎤", kind_label="Mock interview",
        )
        _safe_send(db, kind="mock_panel_invite", to=email,
                   subject=effective_subject(db, "mock_panel_invite", {"when": when, "subject_name": subj_name},
                                     f"You're interviewing {subj_name} — {when}"),
                   html=html, text=text)


def _notify_feedback(db: Session, m: MockInterview) -> None:
    """Email the trainee their mock feedback once it's been submitted."""
    subj_email, subj_name = _subject_contact(db, m)
    if not subj_email:
        return
    rows = []
    if m.score is not None:
        rows.append(("Score", f"{m.score}/10"))
    if m.improvement_areas:
        rows.append(("Areas to improve", m.improvement_areas))
    if m.final_recommendation:
        rows.append(("Recommendation", m.final_recommendation))
    # A score out of 10 carries the mood: praise reads green, a low score
    # shouldn't read like a celebration.
    tone = "info" if m.score is None else ("success" if m.score >= 7 else "warning" if m.score >= 5 else "danger")
    html, text = render_notification(
        audience="internal",
        kind="mock_feedback", db=db,
        template_context={"when": _fmt_when(m), "score": m.score},
        heading="Your mock interview feedback",
        recipient_name=(subj_name or "").strip().split(" ")[0] or None,
        lead=f"Feedback from your mock on {_fmt_when(m)} is ready.",
        details=rows or None,
        note=(m.panel_feedback or "").strip() or None,
        note_label="From your interviewer",
        stat=(f"{m.score}/10", "score") if m.score is not None else None,
        tone=tone, badge="📣", kind_label="Mock interview",
        preheader=f"Score {m.score}/10" if m.score is not None else "Your feedback is ready",
        cta_url=f"{(get_settings().frontend_url or '').rstrip('/')}/admin/mocks",
        cta_label="Open mock interviews",
    )
    _safe_send(db, kind="mock_feedback", to=subj_email, audience="candidate",
               subject=effective_subject(db, "mock_feedback", {"when": _fmt_when(m), "score": m.score},
                          f"Your mock interview feedback — {_fmt_when(m)}"),
               html=html, text=text)


def _safe_send(db: Session, *, kind: str, to: str, subject: str, html: str,
               text: str | None = None, audience: str = "internal") -> None:
    """Mail is best-effort: a queue failure must not fail the mock action.
    Delivery (with retry) happens via the email outbox drain. A resource can
    be an external market profile — candidate-facing sends must say so, which
    turns on the external-mail rules (List-Unsubscribe etc.)."""
    try:
        queue_email(db, kind=kind, to_email=to, subject=subject, html=html, text=text,
                    audience=audience)
        db.commit()
    except Exception as e:  # noqa: BLE001
        log.warning("mock email queue failed to=%s subject=%r err=%s", to, subject, e)


def _out(m: MockInterview) -> MockOut:
    return MockOut(
        id=m.id, user_id=m.user_id, candidate_id=m.candidate_id,
        mock_date=m.mock_date, mode=m.mode, domain_skill=m.domain_skill,
        panel_member_ids=m.panel_member_ids, status=m.status, score=m.score,
        panel_feedback=m.panel_feedback, improvement_areas=m.improvement_areas,
        final_recommendation=m.final_recommendation, created_by_id=m.created_by_id,
        created_at=m.created_at, updated_at=m.updated_at,
    )


@router.get("", response_model=List[MockOut])
def list_mocks(
    user_id: Optional[str] = Query(None),
    candidate_id: Optional[str] = None,
    status: Optional[str] = None,
    panel_member_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    q = db.query(MockInterview).filter(MockInterview.deleted_at.is_(None))
    if user_id == "me":
        q = q.filter(MockInterview.user_id == current["id"])
    elif user_id:
        q = q.filter(MockInterview.user_id == user_id)
    if candidate_id:
        q = q.filter(MockInterview.candidate_id == candidate_id)
    if status:
        q = q.filter(MockInterview.status == status)
    rows = q.order_by(MockInterview.mock_date.desc()).limit(500).all()
    # In-memory filter for panel member (JSON array)
    if panel_member_id:
        rows = [
            r for r in rows
            if r.panel_member_ids and panel_member_id in r.panel_member_ids
        ]
    return [_out(r) for r in rows]


@router.post("", response_model=MockOut)
def create_mock(
    data: MockCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    m = MockInterview(
        user_id=data.user_id, candidate_id=data.candidate_id,
        mock_date=data.mock_date, mode=data.mode, domain_skill=data.domain_skill,
        panel_member_ids=data.panel_member_ids,
        status="pending", created_by_id=current["id"],
    )
    db.add(m)
    db.commit()
    db.refresh(m)
    # calendar first so the email can carry the Meet link
    _push_mock_event(db, m)
    _notify_scheduled(db, m)
    return _out(m)


@router.patch("/{mock_id}", response_model=MockOut)
def update_mock(
    mock_id: str, data: MockUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    m = db.query(MockInterview).filter(
        MockInterview.id == mock_id, MockInterview.deleted_at.is_(None),
    ).first()
    if not m:
        raise HTTPException(status_code=404, detail="Mock not found")
    was_pending = m.status == "pending"
    changed = data.model_dump(exclude_unset=True)
    for field, value in changed.items():
        setattr(m, field, value)
    db.commit()
    db.refresh(m)
    # keep the calendar honest: a reschedule or panel change patches the SAME
    # event (attendees get Google's update email), never a duplicate invite
    if m.gcal_event_id and m.created_by_id and (
            "mock_date" in changed or "panel_member_ids" in changed):
        from app.services.calendar import update_event
        try:
            subj_email, _ = _subject_contact(db, m)
            attendees = [e for e in
                         [subj_email] + [e for e, _ in _panel_contacts(db, m)] if e]
            update_event(
                db, m.created_by_id, m.gcal_event_id,
                start=m.mock_date,
                end=m.mock_date + timedelta(minutes=MOCK_DURATION_MIN),
                attendee_emails=attendees,
            )
        except Exception:  # noqa: BLE001
            log.warning("mock calendar update failed for %s", m.id, exc_info=True)
    elif not m.gcal_event_id and "mock_date" in changed and m.status == "pending":
        _push_mock_event(db, m)  # scheduled later, or the first push failed
    # Feedback submitted = the mock left "pending" (Outcome is required on the
    # feedback form). Keyed on the transition so later edits don't re-notify.
    if was_pending and m.status != "pending":
        _notify_feedback(db, m)
        if m.status == "qualified" and m.candidate_id:
            _suggest_bench(db, m)
    return _out(m)


@router.delete("/{mock_id}")
def delete_mock(
    mock_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    m = db.query(MockInterview).filter(MockInterview.id == mock_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Not found")
    is_admin = bool(current.get("is_admin"))
    if not is_admin and m.created_by_id != current["id"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    m.deleted_at = datetime.now(timezone.utc)
    # take the invite off everyone's calendar too — Google mails the cancellation
    if m.gcal_event_id and m.created_by_id:
        from app.services.calendar import delete_event
        try:
            delete_event(db, m.created_by_id, m.gcal_event_id)
            m.gcal_event_id = None
        except Exception:  # noqa: BLE001
            log.warning("mock calendar delete failed for %s", m.id, exc_info=True)
    db.commit()
    return {"deleted": True}


def _suggest_bench(db: Session, m: MockInterview) -> None:
    """A passing mock is how a resource earns the bench (Q6) — tell whoever
    manages them, with a one-click path. Suggestion only: RM confirms."""
    from app.models.resources import Resource
    from app.models.candidate import Candidate
    from app.models.permission import Profile
    from app.models.user import User
    from app.services.notifications import notify

    r = db.query(Resource).filter(Resource.candidate_id == m.candidate_id).first()
    if not r or r.excluded_at or r.state != "training":
        return
    cand = db.query(Candidate).filter(Candidate.id == m.candidate_id).first()
    targets = [r.added_by_id] if r.added_by_id else []
    if not targets:
        admin_pid = db.query(Profile.id).filter(Profile.name == "Administrator").scalar()
        if admin_pid:
            targets = [u[0] for u in db.query(User.id).filter(
                User.profile_id == admin_pid, User.active.is_(True)).all()]
    if not targets:
        return
    notify(
        db, user_ids=targets, actor_id=None,
        kind="resource_ready_suggested",
        title=f"{cand.full_name if cand else 'A resource'} passed the mock — move to Bench?",
        body=(f"Qualified{f' · score {m.score:g}' if m.score is not None else ''}"
              f"{f' · {m.domain_skill}' if m.domain_skill else ''}. "
              "Bench means client-facing and sellable — confirm on the roster."),
        payload={"resource_id": r.id, "mock_id": m.id},
        also_email=True,
        email_link_path="/admin/resources",
        email_dedupe_key=f"resource-ready:{r.id}:{m.id}",
        in_app_dedupe_window_hours=20,
        bd_copy=False,
    )
    db.commit()
