from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import require, filter_by_scope
from datetime import timedelta
from app.models.interview import Interview
from app.models.candidate import Candidate
from app.models.company import Company
from app.models.meeting import Meeting
from app.models.user import User
from app.models.comment import Comment
from app.services.entity_settings import load_definitions
from app.services.activity import log as log_activity, diff_payload
from app.schemas.custom_fields import (
    validate_custom_fields_payload,
    validate_partial_custom_fields,
)
from app.schemas.interview import InterviewCreate, InterviewUpdate, InterviewOut, InterviewListRequest

router = APIRouter(prefix="/interviews", tags=["Interviews"])

ENTITY = "interview"


def _assert_candidate_visible(
    db: Session, user_id: str, candidate_id: str, action: str,
) -> None:
    """Return 404 unless `user_id` can see/edit/delete `candidate_id` under their candidates scope.

    Interviews live underneath a candidate; gating by candidate visibility prevents
    a recruiter from poking at another recruiter's interviews via candidate_id.
    """
    q = db.query(Candidate).filter(Candidate.id == candidate_id, Candidate.deleted_at.is_(None))
    q = filter_by_scope(
        q, db=db, user_id=user_id,
        module="candidates", action=action, owner_column=Candidate.owner_id,
    )
    if not q.first():
        raise HTTPException(status_code=404, detail="Candidate not found")


def _to_out(
    i: Interview, meet_link: str | None = None,
    subject_name: str | None = None,
    company_name: str | None = None,
) -> InterviewOut:
    kind = "employee" if i.interviewee_user_id else ("candidate" if i.candidate_id else None)
    return InterviewOut(
        id=i.id,
        candidate_id=i.candidate_id,
        interviewee_user_id=i.interviewee_user_id,
        subject_name=subject_name,
        subject_kind=kind,
        company_id=i.company_id,
        company_name=company_name,
        engagement_id=i.engagement_id,
        jd_id=i.jd_id,
        stage=i.stage,
        status=i.status,
        format=i.format,
        location=i.location,
        scheduled_at=i.scheduled_at,
        completed_at=i.completed_at,
        interviewer_user_ids=i.interviewer_user_ids,
        score=i.score,
        feedback=i.feedback,
        meeting_id=i.meeting_id,
        meet_link=meet_link,
        custom_fields=i.custom_fields or {},
        created_at=i.created_at,
        updated_at=i.updated_at,
    )


def _subject(db: Session, i: Interview) -> tuple[str | None, str | None]:
    """Resolve (display_name, email) for the interview's subject — candidate or
    employee."""
    if i.candidate_id:
        c = db.query(Candidate).filter(Candidate.id == i.candidate_id).first()
        return (c.full_name, c.primary_email) if c else (None, None)
    if i.interviewee_user_id:
        u = db.query(User).filter(User.id == i.interviewee_user_id).first()
        return (u.name, u.email) if u else (None, None)
    return (None, None)


def _maybe_create_meeting(db: Session, i: Interview, actor_id: str) -> str | None:
    """Auto-create a Google Calendar meeting (with Meet link + invites) for a
    scheduled interview, when there's a time AND the subject has an email.

    Best-effort: a calendar push failure (e.g. organizer hasn't connected
    Google) must not block saving the interview. Returns a warning string on
    failure, else None.
    """
    if not i.scheduled_at:
        return None
    subj_name, subj_email = _subject(db, i)
    if not subj_email:
        return None  # no one to invite → skip per product decision
    from app.services.calendar import push_meeting

    title = f"{(i.stage or 'Interview').title()} interview — {subj_name or ''}".strip()
    m = Meeting(
        title=title,
        description=(i.feedback or None),
        location=i.location,
        start_at=i.scheduled_at,
        end_at=i.scheduled_at + timedelta(hours=1),
        status="scheduled",
        organizer_id=actor_id,
        attendee_user_ids=i.interviewer_user_ids or [],
        attendee_emails=[subj_email],
        entity_type="interview",
        entity_id=i.id,
    )
    db.add(m)
    db.flush()
    i.meeting_id = m.id
    try:
        push_meeting(db, m)
    except Exception as e:
        db.commit()
        return f"Interview saved, but the calendar invite wasn't sent: {e}"
    db.commit()
    return None


@router.get("", response_model=List[InterviewOut])
def list_(
    candidate_id: str | None = Query(None),
    jd_id: str | None = Query(None),
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "view")),
):
    if not candidate_id and not jd_id:
        raise HTTPException(status_code=400, detail="candidate_id or jd_id is required")
    q = db.query(Interview)
    if candidate_id:
        # Per-candidate: gate by candidate visibility.
        _assert_candidate_visible(db, current["id"], candidate_id, "view")
        q = q.filter(Interview.candidate_id == candidate_id)
    if jd_id:
        q = q.filter(Interview.jd_id == jd_id)
    rows = (
        q.order_by(Interview.scheduled_at.desc().nullslast(), Interview.created_at.desc())
        .all()
    )
    # Batch-load meet links for rows that have a linked meeting.
    meeting_ids = [r.meeting_id for r in rows if r.meeting_id]
    links: dict[str, str | None] = {}
    if meeting_ids:
        for m in db.query(Meeting).filter(Meeting.id.in_(meeting_ids)).all():
            links[m.id] = m.meet_link
    return [_to_out(r, meet_link=links.get(r.meeting_id) if r.meeting_id else None) for r in rows]


def _rows_to_out(db: Session, rows: list[Interview]) -> list[InterviewOut]:
    """Serialize a batch of interviews, resolving meet links + subject names
    without per-row N+1 queries."""
    meeting_ids = [r.meeting_id for r in rows if r.meeting_id]
    links: dict[str, str | None] = {}
    if meeting_ids:
        for m in db.query(Meeting).filter(Meeting.id.in_(meeting_ids)).all():
            links[m.id] = m.meet_link
    cand_ids = {r.candidate_id for r in rows if r.candidate_id}
    user_ids = {r.interviewee_user_id for r in rows if r.interviewee_user_id}
    cand_names = {
        c.id: c.full_name
        for c in (db.query(Candidate).filter(Candidate.id.in_(cand_ids)).all() if cand_ids else [])
    }
    user_names = {
        u.id: u.name
        for u in (db.query(User).filter(User.id.in_(user_ids)).all() if user_ids else [])
    }
    comp_ids = {r.company_id for r in rows if r.company_id}
    comp_names = {
        c.id: c.name
        for c in (db.query(Company).filter(Company.id.in_(comp_ids)).all() if comp_ids else [])
    }
    out = []
    for r in rows:
        name = cand_names.get(r.candidate_id) if r.candidate_id else user_names.get(r.interviewee_user_id)
        out.append(_to_out(
            r,
            meet_link=links.get(r.meeting_id) if r.meeting_id else None,
            subject_name=name,
            company_name=comp_names.get(r.company_id) if r.company_id else None,
        ))
    return out


@router.post("/list", response_model=List[InterviewOut])
def list_global(
    body: InterviewListRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "view")),
):
    """Global, filterable interview list (Interviews tab in Resume Analyser)."""
    q = db.query(Interview)
    if body.stage:
        q = q.filter(Interview.stage.in_(body.stage))
    if body.status:
        q = q.filter(Interview.status.in_(body.status))
    if body.format:
        q = q.filter(Interview.format == body.format)
    if body.jd_id:
        q = q.filter(Interview.jd_id == body.jd_id)
    if body.company_id:
        q = q.filter(Interview.company_id == body.company_id)
    if body.candidate_id:
        q = q.filter(Interview.candidate_id == body.candidate_id)
    if body.interviewee_user_id:
        q = q.filter(Interview.interviewee_user_id == body.interviewee_user_id)
    if body.subject_kind == "candidate":
        q = q.filter(Interview.candidate_id.isnot(None))
    elif body.subject_kind == "employee":
        q = q.filter(Interview.interviewee_user_id.isnot(None))
    if body.interviewer_user_id:
        # interviewer_user_ids is a JSONB array of user ids.
        q = q.filter(Interview.interviewer_user_ids.contains([body.interviewer_user_id]))
    if body.start_date:
        q = q.filter(Interview.scheduled_at >= body.start_date)
    if body.end_date:
        q = q.filter(Interview.scheduled_at <= body.end_date)
    rows = (
        q.order_by(Interview.scheduled_at.desc().nullslast(), Interview.created_at.desc())
        .offset(body.offset).limit(body.limit).all()
    )
    return _rows_to_out(db, rows)


def _sync_assignment(db: Session, candidate_id: str, jd_id: str, actor_id: str) -> None:
    """A client interview against a Requirement IS pipeline activity: the
    submission moves to 'interviewing' (created first if the person was never
    formally submitted — e.g. a bench resource interviewed directly). One
    story per person per requirement; the roster's Client-Interview state
    derives from exactly this."""
    from app.models.jd import JDAssignment

    a = (
        db.query(JDAssignment)
        .filter(JDAssignment.jd_id == jd_id, JDAssignment.candidate_id == candidate_id)
        .first()
    )
    if a is None:
        db.add(JDAssignment(
            jd_id=jd_id, candidate_id=candidate_id,
            status="interviewing", submitted_by_id=actor_id,
            notes="Auto-created: interview scheduled directly",
        ))
    elif a.status == "submitted":
        a.status = "interviewing"


@router.post("", response_model=InterviewOut)
def create(
    data: InterviewCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "create")),
):
    # Exactly one subject: candidate (external) or employee (internal).
    if bool(data.candidate_id) == bool(data.interviewee_user_id):
        raise HTTPException(
            status_code=400,
            detail="Provide exactly one of candidate_id or interviewee_user_id",
        )
    if data.candidate_id:
        _assert_candidate_visible(db, current["id"], data.candidate_id, "view")
    else:
        if not db.query(User).filter(User.id == data.interviewee_user_id).first():
            raise HTTPException(status_code=404, detail="Employee not found")
    defs = load_definitions(db, ENTITY)
    try:
        cf = validate_custom_fields_payload(defs, data.custom_fields, enforce_required=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    i = Interview(
        candidate_id=data.candidate_id,
        interviewee_user_id=data.interviewee_user_id,
        company_id=data.company_id,
        engagement_id=data.engagement_id,
        jd_id=data.jd_id,
        stage=data.stage,
        status=data.status,
        format=data.format,
        location=data.location,
        scheduled_at=data.scheduled_at,
        completed_at=data.completed_at,
        interviewer_user_ids=data.interviewer_user_ids,
        score=data.score,
        feedback=data.feedback,
        custom_fields=cf,
        created_by=current["id"],
    )
    if data.candidate_id and data.jd_id and data.status not in ("cancelled", "no_show"):
        _sync_assignment(db, data.candidate_id, data.jd_id, current["id"])
    db.add(i)
    # AUT-19: an interview against a JD+candidate moves that submission to
    # "interviewing" automatically — the pipeline reflects reality without a
    # second manual step (and the stage-move notification fires as usual).
    if i.jd_id and i.candidate_id:
        from app.models.jd import JDAssignment as _JDA
        sub = (
            db.query(_JDA)
            .filter(
                _JDA.jd_id == i.jd_id, _JDA.candidate_id == i.candidate_id,
                _JDA.deleted_at.is_(None), _JDA.status == "submitted",
            )
            .first()
        )
        if sub:
            # AUT-19 keeps the underlying status in step with the interview, but
            # sends nothing (2026-08-27): "interviewing" is one of the stages the
            # two-state Profiles UI deliberately hides, so an email about it
            # described a change the recruiter could not see anywhere.
            sub.status = "interviewing"
    db.commit()
    db.refresh(i)
    payload = {"interview_id": i.id, "stage": i.stage, "status": i.status,
               "scheduled_at": i.scheduled_at.isoformat() if i.scheduled_at else None}
    if i.candidate_id:
        log_activity(db, entity_type="candidate", entity_id=i.candidate_id,
                     action="interview_scheduled", actor_id=current["id"], payload=payload)
    elif i.interviewee_user_id:
        log_activity(db, entity_type="user", entity_id=i.interviewee_user_id,
                     action="interview_scheduled", actor_id=current["id"], payload=payload)
    if i.company_id:
        log_activity(db, entity_type="company", entity_id=i.company_id,
                     action="interview_scheduled", actor_id=current["id"],
                     payload={**payload, "candidate_id": i.candidate_id})
    # Auto-send the calendar + Meet invite (best-effort).
    _maybe_create_meeting(db, i, current["id"])
    db.refresh(i)
    meet_link = None
    if i.meeting_id:
        m = db.query(Meeting).filter(Meeting.id == i.meeting_id).first()
        meet_link = m.meet_link if m else None
    subj_name, _ = _subject(db, i)
    return _to_out(i, meet_link=meet_link, subject_name=subj_name)


@router.patch("/{interview_id}", response_model=InterviewOut)
def update(
    interview_id: str,
    data: InterviewUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "edit")),
):
    i = db.query(Interview).filter(Interview.id == interview_id).first()
    if not i:
        raise HTTPException(status_code=404, detail="Interview not found")
    # Candidate interviews gate on candidate visibility; employee interviews
    # don't have a candidate to gate on (interviews:edit permission suffices).
    if i.candidate_id:
        _assert_candidate_visible(db, current["id"], i.candidate_id, "edit")
    before = {"stage": i.stage, "status": i.status, "score": i.score}
    fields = data.model_dump(exclude_unset=True)
    cf_patch = fields.pop("custom_fields", None)
    for k, v in fields.items():
        setattr(i, k, v)
    if cf_patch is not None:
        defs = load_definitions(db, ENTITY)
        try:
            normalized = validate_partial_custom_fields(defs, cf_patch)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        existing = dict(i.custom_fields or {})
        for def_id, val in normalized.items():
            if val is None:
                existing.pop(def_id, None)
            else:
                existing[def_id] = val
        i.custom_fields = existing
        flag_modified(i, "custom_fields")
    db.commit()
    db.refresh(i)
    after = {"stage": i.stage, "status": i.status, "score": i.score}
    diff = diff_payload(before, after)
    if diff:
        action = "interview_status_changed" if "status" in diff or "stage" in diff else "interview_updated"
        payload = {"interview_id": i.id, **diff}
        if i.candidate_id:
            log_activity(db, entity_type="candidate", entity_id=i.candidate_id,
                         action=action, actor_id=current["id"], payload=payload)
        elif i.interviewee_user_id:
            log_activity(db, entity_type="user", entity_id=i.interviewee_user_id,
                         action=action, actor_id=current["id"], payload=payload)
        if i.company_id:
            log_activity(db, entity_type="company", entity_id=i.company_id,
                         action=action, actor_id=current["id"],
                         payload={**payload, "candidate_id": i.candidate_id})
        # Post a system note into the interview thread so status changes are
        # visible alongside the discussion.
        if before["status"] != after["status"]:
            db.add(Comment(
                entity_type="interview", entity_id=i.id,
                author_id=current["id"],
                body=f"Status changed: {before['status'].replace('_', ' ')} → {after['status'].replace('_', ' ')}",
            ))
            db.commit()
    subj_name, _ = _subject(db, i)
    return _to_out(i, subject_name=subj_name)


@router.delete("/{interview_id}")
def delete(
    interview_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "delete")),
):
    i = db.query(Interview).filter(Interview.id == interview_id).first()
    if not i:
        raise HTTPException(status_code=404, detail="Interview not found")
    _assert_candidate_visible(db, current["id"], i.candidate_id, "edit")
    snapshot = {"interview_id": i.id, "candidate_id": i.candidate_id, "company_id": i.company_id, "stage": i.stage}
    candidate_id = i.candidate_id
    company_id = i.company_id
    db.delete(i)
    db.commit()
    log_activity(db, entity_type="candidate", entity_id=candidate_id,
                 action="interview_deleted", actor_id=current["id"], payload=snapshot)
    if company_id:
        log_activity(db, entity_type="company", entity_id=company_id,
                     action="interview_deleted", actor_id=current["id"], payload=snapshot)
    return {"ok": True}
