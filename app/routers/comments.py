"""Polymorphic comment threads for leads and tasks.

Endpoints:
  GET    /comments/{entity_type}/{entity_id}        list (newest first)
  POST   /comments/{entity_type}/{entity_id}        create + notify watchers
  PATCH  /comments/{comment_id}                     edit own
  DELETE /comments/{comment_id}                     soft-delete own (or admin)

Permissions: viewing/creating follows the parent entity's `view` permission;
editing/deleting requires authorship (admin can override delete).

On comment create, we notify the lead owner (for leads) or the task assignee +
originator (for tasks). The actor is automatically excluded by `notify()`, so
posting on your own task does NOT email you back.
"""
from datetime import datetime, timezone
from typing import List, Optional
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.jwt import get_current_user
from app.auth.permissions import filter_by_scope
from app.models.comment import Comment
from app.models.lead import Lead
from app.models.task import Task
from app.models.interview import Interview
from app.models.jd import JobDescription, JDAssignment
from app.models.candidate import Candidate
from app.models.company import Company
from app.services.activity import log as log_activity
from app.services.notifications import notify
from app.models.document import Document
from app.schemas.comment import (
    CommentCreate, CommentUpdate, CommentOut, CommentListResponse, CommentAttachment,
)


router = APIRouter(prefix="/comments", tags=["Comments"])

ENTITY_TYPES = ("lead", "task", "interview", "jd", "screening", "offer", "letter")

# App-default display timezone for human-facing email timestamps (IST).
_APP_TZ = "Asia/Kolkata"


def _relevant_interview(db: Session, jd_id: str, candidate_id: Optional[str]):
    """The interview whose schedule best describes this JD discussion: the
    nearest upcoming scheduled one (scoped to the tagged candidate when given),
    else the most recent interview with a time."""
    q = db.query(Interview).filter(
        Interview.jd_id == jd_id, Interview.scheduled_at.isnot(None),
    )
    if candidate_id:
        q = q.filter(Interview.candidate_id == candidate_id)
    now = datetime.now(timezone.utc)
    upcoming = (
        q.filter(Interview.status == "scheduled", Interview.scheduled_at >= now)
        .order_by(Interview.scheduled_at.asc())
        .first()
    )
    return upcoming or q.order_by(Interview.scheduled_at.desc()).first()


def _jd_comment_email(
    db: Session, jd: JobDescription, body_text: str,
    candidate_id: Optional[str], subject_name: Optional[str],
) -> str:
    """Full email body for a JD discussion post: client + candidate + interview
    schedule context, followed by the complete post text (no truncation)."""
    lines: List[str] = []
    if jd.client_company_id:
        client = db.query(Company).filter(Company.id == jd.client_company_id).first()
        if client:
            lines.append(f"Client: {client.name}")
    if subject_name:
        lines.append(f"Candidate: {subject_name}")
    iv = _relevant_interview(db, jd.id, candidate_id)
    if iv and iv.scheduled_at:
        when = iv.scheduled_at
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        local = when.astimezone(ZoneInfo(_APP_TZ))
        stage = (iv.stage or "").replace("_", " ").title()
        label = f"{stage} interview" if stage else "Interview"
        lines.append(f"{label}: {local.strftime('%b %d, %Y, %I:%M %p')} IST")
    header = "\n".join(lines)
    return f"{header}\n\n{body_text}" if header else body_text


def _to_out(
    c: Comment, attachments: list | None = None, subject_name: str | None = None,
) -> CommentOut:
    return CommentOut(
        id=c.id, entity_type=c.entity_type, entity_id=c.entity_id,
        author_id=c.author_id, body=c.body, kind=c.kind or "note",
        subject_candidate_id=c.subject_candidate_id,
        subject_candidate_name=subject_name,
        attachments=[
            CommentAttachment(id=d.id, name=d.name, content_type=d.content_type, size_bytes=d.size_bytes)
            for d in (attachments or [])
        ],
        created_at=c.created_at, updated_at=c.updated_at,
    )


def _check_entity_access(
    db: Session, entity_type: str, entity_id: str, current: dict, action: str,
):
    """Raise 404 if the user can't see the parent entity. Returns the entity."""
    if entity_type not in ENTITY_TYPES:
        raise HTTPException(status_code=400, detail=f"Unsupported entity_type: {entity_type}")
    if entity_type == "lead":
        base = db.query(Lead).filter(Lead.id == entity_id, Lead.deleted_at.is_(None))
        base = filter_by_scope(
            base, db=db, user_id=current["id"],
            module="leads", action=action, owner_column=Lead.owner_id,
        )
    elif entity_type == "task":
        base = db.query(Task).filter(Task.id == entity_id, Task.deleted_at.is_(None))
        base = filter_by_scope(
            base, db=db, user_id=current["id"],
            module="tasks", action=action, owner_column=Task.assignee_id,
        )
    elif entity_type == "interview":
        base = db.query(Interview).filter(Interview.id == entity_id)
        base = filter_by_scope(
            base, db=db, user_id=current["id"],
            module="interviews", action=action, owner_column=Interview.created_by,
        )
    elif entity_type == "screening":
        # AI-screener report thread — hiring manager, BD and recruiter leave
        # remarks for each other on the drawer (Satish 2026-09-16).
        from app.models.screening import ScreeningSession
        base = db.query(ScreeningSession).filter(
            ScreeningSession.id == entity_id, ScreeningSession.deleted_at.is_(None),
        )
        base = filter_by_scope(
            base, db=db, user_id=current["id"],
            module="interviews", action=action, owner_column=ScreeningSession.created_by_id,
        )
    elif entity_type == "offer":
        # offer letter thread — HR and the recruiter; gated like the module (offers view, allowlist included)
        from app.models.offer import Offer
        base = db.query(Offer).filter(Offer.id == entity_id, Offer.deleted_at.is_(None))
        base = filter_by_scope(base, db=db, user_id=current["id"], module="offers", action=action, owner_column=Offer.created_by_id)
    elif entity_type == "letter":
        from app.models.letter import Letter
        base = db.query(Letter).filter(Letter.id == entity_id, Letter.deleted_at.is_(None))
        base = filter_by_scope(base, db=db, user_id=current["id"], module="offers", action=action, owner_column=Letter.created_by_id)
    else:  # jd
        base = db.query(JobDescription).filter(
            JobDescription.id == entity_id, JobDescription.deleted_at.is_(None),
        )
        base = filter_by_scope(
            base, db=db, user_id=current["id"],
            module="jds", action=action, owner_column=JobDescription.assigned_to_user_id,
        )
    row = base.first()
    if not row:
        raise HTTPException(status_code=404, detail=f"{entity_type} not found")
    return row


@router.get("/{entity_type}/{entity_id}", response_model=CommentListResponse)
def list_comments(
    entity_type: str,
    entity_id: str,
    subject_candidate_id: Optional[str] = Query(None),
    limit: int = Query(50, le=200),
    offset: int = 0,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    _check_entity_access(db, entity_type, entity_id, current, action="view")
    base = (
        db.query(Comment)
        .filter(
            Comment.entity_type == entity_type,
            Comment.entity_id == entity_id,
            Comment.deleted_at.is_(None),
        )
        .order_by(Comment.created_at.desc())
    )
    if subject_candidate_id:
        base = base.filter(Comment.subject_candidate_id == subject_candidate_id)
    total = base.count()
    rows = base.offset(offset).limit(limit).all()
    # Batch-load attachments for these comments.
    by_comment: dict[str, list] = {}
    if rows:
        docs = (
            db.query(Document)
            .filter(Document.comment_id.in_([r.id for r in rows]), Document.deleted_at.is_(None))
            .all()
        )
        for d in docs:
            by_comment.setdefault(d.comment_id, []).append(d)
    # Batch-resolve candidate names for posts scoped to a specific profile.
    names_by_cand: dict[str, str] = {}
    subj_ids = {r.subject_candidate_id for r in rows if r.subject_candidate_id}
    if subj_ids:
        for cand in db.query(Candidate).filter(Candidate.id.in_(subj_ids)).all():
            names_by_cand[cand.id] = cand.full_name
    return CommentListResponse(
        rows=[
            _to_out(r, by_comment.get(r.id), names_by_cand.get(r.subject_candidate_id))
            for r in rows
        ],
        total=total,
    )


@router.post("/{entity_type}/{entity_id}", response_model=CommentOut)
def create_comment(
    entity_type: str,
    entity_id: str,
    data: CommentCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    entity = _check_entity_access(db, entity_type, entity_id, current, action="view")

    # Optional candidate scoping is only meaningful on JD threads, and the
    # candidate must actually be submitted to this JD.
    subject_name: str | None = None
    if data.subject_candidate_id:
        if entity_type != "jd":
            raise HTTPException(
                status_code=400, detail="Candidate tagging is only supported on JD discussions",
            )
        cand = (
            db.query(Candidate)
            .join(JDAssignment, JDAssignment.candidate_id == Candidate.id)
            .filter(
                JDAssignment.jd_id == entity_id,
                JDAssignment.candidate_id == data.subject_candidate_id,
                JDAssignment.deleted_at.is_(None),
            )
            .first()
        )
        if not cand:
            raise HTTPException(status_code=400, detail="Candidate is not submitted to this JD")
        subject_name = cand.full_name

    c = Comment(
        entity_type=entity_type,
        entity_id=entity_id,
        author_id=current["id"],
        body=data.body,
        kind=data.kind,
        subject_candidate_id=data.subject_candidate_id,
    )
    db.add(c)
    # A discussion post IS activity — bump the requirement's freshness so the
    # staleness signal stays honest through normal standup use.
    if entity_type == "jd":
        from datetime import datetime, timezone as _tz
        entity.updated_at = datetime.now(_tz.utc)
    db.commit()
    db.refresh(c)

    log_activity(
        db, entity_type=entity_type, entity_id=entity_id,
        action="commented", actor_id=current["id"],
        payload={"comment_id": c.id, "preview": data.body[:200]},
    )

    # Build the watcher set + notification subject/link per entity type.
    watcher_ids: list[str] = []
    title_subject = entity_id
    link_path = ""
    email_body: str | None = None  # fuller email body (falls back to truncated in-app body)

    def _add(*ids):
        for uid in ids:
            if uid and uid not in watcher_ids:
                watcher_ids.append(uid)

    if entity_type == "lead":
        _add(entity.owner_id, entity.created_by)
        title_subject = entity.full_name
        link_path = f"/admin/leads?id={entity_id}"
    elif entity_type == "task":
        _add(entity.assignee_id, entity.originator_id)
        title_subject = entity.title
        link_path = f"/admin/my-tasks?task={entity_id}"
    elif entity_type == "interview":
        # Panel + creator (+ candidate owner if external candidate).
        _add(*(entity.interviewer_user_ids or []), entity.created_by)
        if entity.candidate_id:
            # Candidate is imported at module top; a function-local re-import here
            # shadowed it and made the earlier candidate-tag query (line ~214)
            # raise UnboundLocalError.
            cand = db.query(Candidate).filter(Candidate.id == entity.candidate_id).first()
            if cand:
                _add(cand.owner_id)
        title_subject = f"{entity.stage} interview"
        link_path = f"/admin/resume-analyzer?tab=interviews&interview={entity_id}"
    elif entity_type == "offer":
        _add(entity.created_by_id)
        cand = db.query(Candidate).filter(Candidate.id == entity.candidate_id).first()
        title_subject = f"offer {entity.ref_no or 'draft'} · {cand.full_name if cand else entity.designation}"
        link_path = f"/admin/offers?id={entity_id}"
    elif entity_type == "letter":
        _add(entity.created_by_id)
        title_subject = f"{entity.kind} letter {entity.ref_no or 'draft'} · {entity.subject_name}"
        link_path = f"/admin/letters?id={entity_id}"
    else:  # jd
        _add(entity.assigned_to_user_id, entity.handler_user_id, entity.created_by_id)
        title_subject = f"{entity.code} · {entity.title}"
        link_path = f"/admin/jds?id={entity_id}"
        email_body = _jd_comment_email(
            db, entity, data.body, data.subject_candidate_id, subject_name,
        )

    # Everyone already in the thread hears the reply — not just the record's
    # owner/assignee. Without this, Nikita's comment on a JD she doesn't own
    # got answered and she never knew (Satish 2026-09-03). notify() drops the
    # actor, so the replier never mails themselves.
    prior = (
        db.query(Comment.author_id)
        .filter(Comment.entity_type == entity_type, Comment.entity_id == entity_id,
                Comment.deleted_at.is_(None), Comment.author_id.isnot(None))
        .distinct().all()
    )
    _add(*[a for (a,) in prior])

    if watcher_ids:
        # Surface the post type (Question / Feedback / Note) in the subject so
        # it's visible in the email + in-app notification.
        label = {"question": "Question", "feedback": "Feedback"}.get(data.kind, "Update")
        ctx = {"label": label, "subject": title_subject, "actor_name": person(current.get("name")),
               "excerpt": excerpt(data.body, 280)}
        if entity_type == "jd":
            ctx.update({"jd_code": entity.code, "jd_title": entity.title})
        notify(
            db, user_ids=watcher_ids, actor_id=current["id"],
            kind=f"{entity_type}_comment",
            title=f"{label} on {title_subject}",
            body=excerpt(data.body, 280),
            email_context=ctx,
            email_body=email_body,
            entity_type=entity_type, entity_id=entity_id,
            also_email=True,
            email_link_path=link_path,
            # Reply-to-post: the reply body becomes a note on this thread. The
            # token is per recipient, so it posts as the person who received
            # the notification — never as whoever the mail was forwarded to.
            reply_hint="Reply to this email and your reply is posted to the discussion.",
            reply_purpose="comment",
            reply_entity=(entity_type, entity_id),
            reply_context=(
                {"subject_candidate_id": data.subject_candidate_id}
                if data.subject_candidate_id else None
            ),
        )

    return _to_out(c, subject_name=subject_name)


@router.patch("/{comment_id}", response_model=CommentOut)
def update_comment(
    comment_id: str,
    data: CommentUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    c = db.query(Comment).filter(
        Comment.id == comment_id, Comment.deleted_at.is_(None),
    ).first()
    if not c:
        raise HTTPException(status_code=404, detail="Comment not found")
    # Edit own only.
    if c.author_id != current["id"]:
        raise HTTPException(status_code=403, detail="Can only edit your own comments")
    c.body = data.body
    db.commit()
    db.refresh(c)
    return _to_out(c)


@router.delete("/{comment_id}")
def delete_comment(
    comment_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    c = db.query(Comment).filter(
        Comment.id == comment_id, Comment.deleted_at.is_(None),
    ).first()
    if not c:
        raise HTTPException(status_code=404, detail="Comment not found")
    is_admin = bool(current.get("is_admin"))
    if c.author_id != current["id"] and not is_admin:
        raise HTTPException(status_code=403, detail="Can only delete your own comments")
    c.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return {"deleted": True}
