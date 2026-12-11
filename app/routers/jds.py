"""Job Descriptions: CRUD + assign-to-user + candidate submissions."""
import logging
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, func, text, false
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.exc import IntegrityError

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import require, filter_by_scope, get_scope
from app.models.user import User
from app.models.company import Company
from app.models.candidate import Candidate
from app.models.resume import ResumeRun
from app.models.jd import JobDescription, JDAssignment, JDRecruiter
from app.models.vendor_share import JDVendorShare
from app.models.document import Document
from app.services.candidate_duplicates import find_duplicates, dismiss_pair, first_contact_ledger
from app.models.comment import Comment
from app.schemas.jd import (
    JDCreate, JDUpdate, JDOut, JDAssignToUser, JDSearchRequest,
    JDSubmissionCreate, JDSubmissionUpdate, JDSubmissionOut, DuplicateDismissRequest, DuplicateCheckRequest, DuplicateMatchOut, FirstContactOut, JDRecruitersSet, JDAttachRun,
    JDTemplateOverride,
)
from app.services.notifications import notify
from app.services.activity import log as log_activity
from app.models.activity import Activity
from app.services.notification_text import IST


router = APIRouter(prefix="/jds", tags=["Job Descriptions"])
log = logging.getLogger(__name__)



# ─── Scope ───────────────────────────────────────────────────────────
def _scope_jds(q, db: Session, user_id: str, action: str):
    """Ownership filter for requirements. A requirement is "yours" if you are
    its recruiter, a co-recruiter, the account manager (handler) or its
    creator — not just assigned_to, which is what the generic helper checks.
    Team scope widens each of those to your direct reports too."""
    scope = get_scope(db, user_id, "jds", action)
    if scope == "all":
        return q
    if scope == "none":
        return q.filter(false())
    ids = [user_id]
    if scope == "team":
        ids += [
            u.id for u in db.query(User.id).filter(
                or_(User.manager_id == user_id, User.secondary_manager_id == user_id)
            ).all()
        ]
    co = db.query(JDRecruiter.jd_id).filter(JDRecruiter.user_id.in_(ids))
    return q.filter(or_(
        JobDescription.assigned_to_user_id.in_(ids),
        JobDescription.handler_user_id.in_(ids),
        JobDescription.created_by_id.in_(ids),
        JobDescription.id.in_(co),
    ))


def _jd_or_raise(db: Session, jd_id: str, user_id: str, action: str, missing: str = "JD not found") -> JobDescription:
    """Load a requirement the caller may `action` on. Out-of-scope edits get a
    403 that says why — the caller has already seen the row in their list, so
    "not found" only reads as a bug. Out-of-scope *views* stay 404 (no leak)."""
    base = db.query(JobDescription).filter(JobDescription.id == jd_id, JobDescription.deleted_at.is_(None))
    jd = _scope_jds(base, db, user_id, action).first()
    if jd:
        return jd
    if action != "view" and base.first() is not None:
        raise HTTPException(
            status_code=403,
            detail=(f"You can only {action} requirements you own — as recruiter, co-recruiter, "
                    "account manager, or creator. Ask the owner or an admin."),
        )
    raise HTTPException(status_code=404, detail=missing)

# ─── Helpers ─────────────────────────────────────────────────────────
def _next_code(db: Session) -> str:
    """JD-YYYY-MM-DD-NN — the day the requirement was fed (IST), then a
    per-day counter. Reads as a date at standup; older JD-YYYY-NNN codes
    stay valid, they just predate this scheme."""
    today = datetime.now(IST).date()
    prefix = f"JD-{today:%Y-%m-%d}-"
    last = (
        db.query(JobDescription.code)
        .filter(JobDescription.code.like(f"{prefix}%"))
        .order_by(JobDescription.code.desc()).first()
    )
    n = 1
    if last and last[0]:
        try:
            n = int(last[0].split("-")[-1]) + 1
        except ValueError:
            pass
    return f"{prefix}{n:02d}"


def _placed_count(db: Session, jd_id: str) -> int:
    """Submissions in "placed" — the numerator of "filled / total positions"."""
    return (
        db.query(func.count(JDAssignment.id))
        .filter(
            JDAssignment.jd_id == jd_id,
            JDAssignment.deleted_at.is_(None),
            JDAssignment.status == "placed",
        )
        .scalar() or 0
    )


def _to_out(
    db: Session, jd: JobDescription,
    sub_count: Optional[int] = None, placed_count: Optional[int] = None,
) -> JDOut:
    client = db.query(Company).filter(Company.id == jd.client_company_id).first() if jd.client_company_id else None
    assignee = db.query(User).filter(User.id == jd.assigned_to_user_id).first() if jd.assigned_to_user_id else None
    handler = db.query(User).filter(User.id == jd.handler_user_id).first() if jd.handler_user_id else None
    if sub_count is None:
        sub_count = (
            db.query(func.count(JDAssignment.id))
            .filter(JDAssignment.jd_id == jd.id, JDAssignment.deleted_at.is_(None))
            .scalar() or 0
        )
    if placed_count is None:
        placed_count = _placed_count(db, jd.id)
    return JDOut(
        id=jd.id, code=jd.code, title=jd.title, description=jd.description,
        client_company_id=jd.client_company_id,
        client_company_name=client.name if client else None,
        client_resume_template_code=client.resume_template_code if client else None,
        department=jd.department,
        location=jd.location, seniority=jd.seniority,
        employment_type=jd.employment_type, rate_or_salary=jd.rate_or_salary,
        budget_monthly=jd.budget_monthly, budget_currency=jd.budget_currency,
        priority=jd.priority,
        positions=jd.positions or 1,
        placed_count=placed_count,
        required_skills=jd.required_skills or [],
        nice_to_have_skills=jd.nice_to_have_skills or [],
        years_of_experience_min=jd.years_of_experience_min,
        years_of_experience_max=jd.years_of_experience_max,
        status=jd.status,
        assigned_to_user_id=jd.assigned_to_user_id,
        assigned_to_user_name=assignee.name if assignee else None,
        handler_user_id=jd.handler_user_id,
        handler_user_name=handler.name if handler else None,
        assigned_at=jd.assigned_at,
        assigned_by_id=jd.assigned_by_id,
        due_date=jd.due_date,
        published_at=jd.published_at,
        created_by_id=jd.created_by_id,
        created_by_user_name=(
            db.query(User.name).filter(User.id == jd.created_by_id).scalar()
            if jd.created_by_id else None
        ),
        custom_fields=jd.custom_fields or {},
        interview_plan=jd.interview_plan,
        apply_enabled=bool(jd.apply_enabled), apply_opened_at=jd.apply_opened_at,
        applicant_count=(db.query(func.count(JDAssignment.id)).filter(JDAssignment.jd_id == jd.id, JDAssignment.source == "public_apply", JDAssignment.deleted_at.is_(None)).scalar() or 0),
        submission_count=sub_count,
        co_recruiters=[
            {"user_id": uid, "name": name}
            for uid, name in (
                db.query(JDRecruiter.user_id, User.name)
                .join(User, User.id == JDRecruiter.user_id)
                .filter(JDRecruiter.jd_id == jd.id)
                .all()
            )
        ],
        comment_count=db.query(Comment).filter(
            Comment.entity_type == "jd",
            Comment.entity_id == jd.id,
            Comment.deleted_at.is_(None),
        ).count(),
        created_at=jd.created_at, updated_at=jd.updated_at,
    )


def _screenings_for_pairs(db: Session, pairs: list[tuple[str, str]]) -> dict:
    """Latest screening per (jd_id, candidate_id), in ONE query.

    The pipeline spans many requirements, so the key has to include the JD:
    the same candidate can be screened against several requirements and each
    verdict belongs to its own. Same precedence as _screenings_for_jd — a
    finished verdict beats an in-flight one, ties break on most recent.
    """
    if not pairs:
        return {}
    from app.models.screening import ScreeningSession
    jd_ids = {j for j, _ in pairs}
    cand_ids = {c for _, c in pairs}
    wanted = set(pairs)
    rows = (
        db.query(ScreeningSession)
        .filter(ScreeningSession.jd_id.in_(jd_ids),
                ScreeningSession.candidate_id.in_(cand_ids),
                ScreeningSession.deleted_at.is_(None))
        .order_by(ScreeningSession.created_at.desc())
        .all()
    )
    done = {"completed", "inconclusive"}
    best: dict = {}
    for r in rows:
        k = (r.jd_id, r.candidate_id)
        if k not in wanted:
            continue          # cross-product from the two IN lists
        cur = best.get(k)
        if cur is None or (r.status in done and cur.status not in done):
            best[k] = r
    return best


def _screenings_for_jd(db: Session, jd_id: str, candidate_ids: list[str]) -> dict:
    """Latest AI screening per candidate on this requirement, in ONE query.

    Surfaced on the requirement so a recruiter sees "this profile was screened,
    here's the verdict" without leaving the page. Deliberately batched: _sub_out
    already runs several per-row queries, and a per-row screening lookup would
    make the profiles list N+1.

    A finished screen wins over an in-flight one (a completed verdict is the
    useful fact); ties break on most recent.
    """
    if not candidate_ids:
        return {}
    from app.models.screening import ScreeningSession
    rows = (
        db.query(ScreeningSession)
        .filter(ScreeningSession.jd_id == jd_id,
                ScreeningSession.candidate_id.in_(candidate_ids),
                ScreeningSession.deleted_at.is_(None))
        .order_by(ScreeningSession.created_at.desc())
        .all()
    )
    done = {"completed", "inconclusive"}
    best: dict = {}
    for r in rows:
        cur = best.get(r.candidate_id)
        if cur is None or (r.status in done and cur.status not in done):
            best[r.candidate_id] = r
    return best


def _sub_out(db: Session, a: JDAssignment, screen=None) -> JDSubmissionOut:
    cand = db.query(Candidate).filter(Candidate.id == a.candidate_id).first()
    run = db.query(ResumeRun).filter(ResumeRun.id == a.resume_run_id).first() if a.resume_run_id else None
    # Vendor attribution: the share it arrived through is the stronger signal
    # (it records how THIS profile reached us); the candidate's own vendor
    # company covers profiles added by hand.
    vendor_id = None
    if a.vendor_share_id:
        vendor_id = db.query(JDVendorShare.vendor_company_id).filter(
            JDVendorShare.id == a.vendor_share_id,
        ).scalar()
    if not vendor_id and cand is not None:
        vendor_id = cand.vendor_company_id
    vendor_name = (
        db.query(Company.name).filter(Company.id == vendor_id).scalar() if vendor_id else None
    )
    return JDSubmissionOut(
        id=a.id, jd_id=a.jd_id, candidate_id=a.candidate_id,
        candidate_name=cand.full_name if cand else None,
        candidate_email=cand.primary_email if cand else None,
        candidate_phone=cand.primary_phone if cand else None,
        candidate_tech_stack=(cand.tech_stack or []) if cand else None,
        candidate_yoe=cand.years_of_experience if cand else None,
        status=a.status,
        resume_run_id=a.resume_run_id,
        resume_run_score_pct=run.score_pct if run else None,
        candidate_resume_document_id=cand.resume_document_id if cand else None,
        vendor_company_id=vendor_id,
        vendor_company_name=vendor_name,
        notes=a.notes,
        submitted_by_id=a.submitted_by_id,
        source=a.source,
        application=a.application,
        screening_id=screen.id if screen else None,
        screening_status=screen.status if screen else None,
        screening_score=screen.overall_score if screen else None,
        screening_recommendation=screen.recommendation if screen else None,
        screening_completed_at=(screen.ended_at if screen else None),
        submitted_at=a.submitted_at,
        decided_at=a.decided_at,
        created_at=a.created_at, updated_at=a.updated_at,
    )


def _log_profile(db: Session, a: JDAssignment, jd: JobDescription, actor_id: str,
                 action: str, extra: Optional[dict] = None) -> None:
    """Append-only trail for profile transitions (attached / selected /
    removed / restored). The two-state UI stays simple while the history
    stays complete — same trick as timesheet_steps. Zero migration: rides
    the generic activities table."""
    cand_name = db.query(Candidate.full_name).filter(Candidate.id == a.candidate_id).scalar()
    payload = {"jd_id": jd.id, "jd_code": jd.code, "jd_title": jd.title, "candidate_name": cand_name}
    if extra:
        payload.update(extra)
    log_activity(db, entity_type="jd_profile", entity_id=a.id, action=action,
                 actor_id=actor_id, payload=payload)


# ─── JD CRUD ─────────────────────────────────────────────────────────
@router.post("", response_model=JDOut)
def create_jd(
    data: JDCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "create")),
):
    if data.years_of_experience_min is not None and data.years_of_experience_max is not None:
        if data.years_of_experience_min > data.years_of_experience_max:
            raise HTTPException(status_code=400, detail="YOE min cannot exceed YOE max")

    client_row = None
    if data.client_company_id:
        client_row = db.query(Company).filter(
            Company.id == data.client_company_id, Company.deleted_at.is_(None)
        ).first()
        if not client_row:
            raise HTTPException(status_code=400, detail="Client company not found")

    # AUT-22: A-priority clients default to high-priority requirements —
    # explicit choices always win.
    if not data.priority and client_row and client_row.priority == "A":
        data.priority = "high"

    payload = data.model_dump(exclude={"assigned_to_user_id"})
    # If assigning at creation, validate user
    assignee = None
    if data.assigned_to_user_id:
        assignee = db.query(User).filter(User.id == data.assigned_to_user_id, User.active == True).first()  # noqa: E712
        if not assignee:
            raise HTTPException(status_code=400, detail="Assignee user not found or inactive")
    # Two people feeding requirements in the same instant can draw the same
    # per-day code; the unique index catches it — take the next number.
    for attempt in range(3):
        jd = JobDescription(code=_next_code(db), created_by_id=current["id"], **payload)
        if assignee:
            jd.assigned_to_user_id = assignee.id
            jd.assigned_at = datetime.now(timezone.utc)
            jd.assigned_by_id = current["id"]
        db.add(jd)
        try:
            db.commit()
            break
        except IntegrityError:
            db.rollback()
            if attempt == 2:
                raise HTTPException(status_code=409, detail="Could not allocate a requirement code — please try again.")
    db.refresh(jd)

    # Notify the assignee on creation if pre-assigned
    if jd.assigned_to_user_id:
        _notify_assigned(db, jd, current["id"])

    # Broadcast to the recruiting team — new requirements shouldn't wait for
    # standup to be discovered (30-min batch window keeps bursts to one email).
    recruiter_ids = [
        r[0] for r in db.execute(text(
            "SELECT u.id FROM users u JOIN profiles p ON p.id = u.profile_id "
            "WHERE p.name = 'Recruiter' AND u.active = TRUE"
        )).fetchall()
        if r[0] != current["id"] and r[0] != jd.assigned_to_user_id
    ]
    # Even with no other recruiter to tell, BD still gets its single copy
    # (notify() sends the BD copy of a bd_copy kind without user recipients).
    notify(
        db, user_ids=recruiter_ids, actor_id=current["id"],
        kind="jd_new_requirement",
        title=f"New requirement: {jd.code} — {jd.title}",
        body=None,
        entity_type="job_description", entity_id=jd.id,
        also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
        party_targets={"recruiters": recruiter_ids},
        email_context=_jd_email_context(db, jd, current["id"]),
        email_dedupe_key=f"jd-new:{jd.id}",
    )
    db.commit()

    # AUT-26/27: async intake — extract skills/YOE from the pasted JD and
    # suggest matching talent-pool candidates. Best-effort; never blocks create.
    try:
        from app.services.jd_intake import kickoff_new_jd
        kickoff_new_jd(jd.id)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("jd intake kickoff failed")
    return _to_out(db, jd, sub_count=0)


def _jd_email_context(db: Session, jd: JobDescription, actor_id: Optional[str]) -> dict:
    client = db.query(Company.name).filter(Company.id == jd.client_company_id).scalar() if jd.client_company_id else None
    actor = db.query(User.name).filter(User.id == actor_id).scalar() if actor_id else None
    return {
        "jd_code": jd.code, "jd_title": jd.title,
        "client": client or "—", "actor_name": actor or "Someone",
    }


def _jd_people(db: Session, jd: JobDescription) -> dict:
    """Party buckets for JD notifications (ids, de-duplicated)."""
    co = [r.user_id for r in db.query(JDRecruiter).filter(JDRecruiter.jd_id == jd.id).all()]
    return {
        "recruiter": [jd.assigned_to_user_id] if jd.assigned_to_user_id else [],
        "co_recruiters": co,
        "account_manager": [jd.handler_user_id] if jd.handler_user_id else [],
    }


def _notify_assigned(db: Session, jd: JobDescription, actor_id: str) -> None:
    if not jd.assigned_to_user_id:
        return
    notify(
        db, user_ids=[jd.assigned_to_user_id], actor_id=actor_id,
        kind="jd_assigned",
        title=f"Assigned to you: {jd.code} — {jd.title}",
        body=(
            f"Due {jd.due_date.strftime('%a, %b %-d')}" if jd.due_date else
            "No due date set."
        ),
        entity_type="job_description", entity_id=jd.id,
        also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
        party_targets={"recruiter": [jd.assigned_to_user_id]},
        email_context=_jd_email_context(db, jd, actor_id),
        # Same assignee on the same day is one email, however it was triggered.
        email_dedupe_key=f"jd-assigned:{jd.id}:{jd.assigned_to_user_id}:{datetime.now(timezone.utc).date().isoformat()}",
    )


@router.post("/search", response_model=List[JDOut])
def search_jds(
    body: JDSearchRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    q = db.query(JobDescription).filter(JobDescription.deleted_at.is_(None))
    q = _scope_jds(q, db, current["id"], "view")
    if body.q:
        like = f"%{body.q}%"
        # Also match the client company name (JD only stores client_company_id,
        # so resolve matching client ids via a subquery).
        client_ids = [
            c.id for c in db.query(Company.id).filter(Company.name.ilike(like)).all()
        ]
        conds = [
            JobDescription.title.ilike(like),
            JobDescription.description.ilike(like),
            JobDescription.code.ilike(like),
        ]
        if client_ids:
            conds.append(JobDescription.client_company_id.in_(client_ids))
        q = q.filter(or_(*conds))
    if body.status:
        q = q.filter(JobDescription.status.in_(body.status))
    if body.assigned_to_user_id == "me":
        # "Mine" includes requirements where I'm a co-recruiter, not just primary.
        q = q.filter(or_(
            JobDescription.assigned_to_user_id == current["id"],
            JobDescription.id.in_(
                db.query(JDRecruiter.jd_id).filter(JDRecruiter.user_id == current["id"])
            ),
        ))
    elif body.assigned_to_user_id == "unassigned":
        q = q.filter(JobDescription.assigned_to_user_id.is_(None))
    elif body.assigned_to_user_id:
        q = q.filter(JobDescription.assigned_to_user_id == body.assigned_to_user_id)
    if body.client_company_id:
        q = q.filter(JobDescription.client_company_id == body.client_company_id)
    if body.skills_any:
        # Match if any of the requested skills appears in required OR nice-to-have
        q = q.filter(or_(
            text("job_descriptions.required_skills ?| :s"),
            text("job_descriptions.nice_to_have_skills ?| :s"),
        )).params(s=body.skills_any)

    rows = q.order_by(JobDescription.created_at.desc()).offset(body.offset).limit(body.limit).all()
    # Bulk submission + placed counts (one query each, not one per row)
    if rows:
        ids = [j.id for j in rows]
        counts = dict(
            db.query(JDAssignment.jd_id, func.count(JDAssignment.id))
            .filter(JDAssignment.jd_id.in_(ids), JDAssignment.deleted_at.is_(None))
            .group_by(JDAssignment.jd_id).all()
        )
        placed = dict(
            db.query(JDAssignment.jd_id, func.count(JDAssignment.id))
            .filter(
                JDAssignment.jd_id.in_(ids), JDAssignment.deleted_at.is_(None),
                JDAssignment.status == "placed",
            )
            .group_by(JDAssignment.jd_id).all()
        )
    else:
        counts, placed = {}, {}
    return [
        _to_out(db, j, sub_count=counts.get(j.id, 0), placed_count=placed.get(j.id, 0))
        for j in rows
    ]


@router.get("/{jd_id}", response_model=JDOut)
def get_jd(jd_id: str, db: Session = Depends(get_db), current: dict = Depends(require("jds", "view"))):
    jd = _jd_or_raise(db, jd_id, current["id"], "view", missing="JD not found")
    return _to_out(db, jd)


@router.patch("/{jd_id}", response_model=JDOut)
def update_jd(
    jd_id: str, data: JDUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    jd = _jd_or_raise(db, jd_id, current["id"], "edit", missing="JD not found")
    old_status = jd.status
    fields = data.model_dump(exclude_unset=True)
    cf = fields.pop("custom_fields", None)
    for k, v in fields.items():
        setattr(jd, k, v)
    # Careers switch: stamp when it opens so the public list can say "posted
    # N days ago"; leave the stamp on close so re-opening keeps history.
    if fields.get("apply_enabled") and not jd.apply_opened_at:
        jd.apply_opened_at = datetime.now(timezone.utc)
    elif "apply_enabled" in fields and fields["apply_enabled"]:
        jd.apply_opened_at = datetime.now(timezone.utc)
    if cf is not None:
        existing = dict(jd.custom_fields or {})
        for k, v in cf.items():
            if v is None:
                existing.pop(k, None)
            else:
                existing[k] = v
        jd.custom_fields = existing
        flag_modified(jd, "custom_fields")
    # Status transitions notify everyone on the requirement — filled is the
    # win nobody hears about today; hold/cancelled matter to the BAM too.
    if "status" in fields and jd.status != old_status:
        people = _jd_people(db, jd)
        recipients = list(dict.fromkeys([u for ids_ in people.values() for u in ids_]))
        if recipients:
            ctx = _jd_email_context(db, jd, current["id"])
            ctx["status"] = jd.status.replace("_", " ")
            notify(
                db, user_ids=recipients, actor_id=current["id"],
                kind="jd_status_changed",
                title=f"{jd.code} is now {jd.status.replace('_', ' ')} — {jd.title}",
                body=None,
                entity_type="job_description", entity_id=jd.id,
                also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
                party_targets=people,
                email_context=ctx,
            )
    db.commit()
    db.refresh(jd)
    return _to_out(db, jd)


@router.post("/{jd_id}/publish", response_model=JDOut)
def set_published(
    jd_id: str, published: bool = True,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """Toggle the internal published state. External pushes (careers page,
    LinkedIn, job boards) are not wired yet — this only stamps published_at so
    the pipeline has a real published flag."""
    jd = db.query(JobDescription).filter(
        JobDescription.id == jd_id, JobDescription.deleted_at.is_(None),
    ).first()
    if not jd:
        raise HTTPException(status_code=404, detail="JD not found")
    jd.published_at = datetime.now(timezone.utc) if published else None
    db.commit()
    db.refresh(jd)
    return _to_out(db, jd)


@router.delete("/{jd_id}")
def delete_jd(jd_id: str, db: Session = Depends(get_db), current: dict = Depends(require("jds", "delete"))):
    jd = _jd_or_raise(db, jd_id, current["id"], "delete", missing="JD not found")
    jd.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True}


# ─── Assign to user ──────────────────────────────────────────────────
@router.post("/{jd_id}/touch", response_model=JDOut)
def touch_jd(
    jd_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """"Confirm active": bump updated_at without changing anything — the
    standup gesture that keeps the staleness signal honest."""
    jd = db.query(JobDescription).filter(
        JobDescription.id == jd_id, JobDescription.deleted_at.is_(None)
    ).first()
    if not jd:
        raise HTTPException(status_code=404, detail="JD not found")
    jd.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(jd)
    return _to_out(db, jd)


@router.post("/{jd_id}/template-override")
def log_template_override(
    jd_id: str,
    body: JDTemplateOverride,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    """The analyser auto-selects a template from the requirement's client. When
    a recruiter picks a different one, record it — a recurring override is the
    signal that the client's configured template is wrong or missing. Telemetry
    only: rides the generic activities table, changes nothing."""
    jd = db.query(JobDescription).filter(
        JobDescription.id == jd_id, JobDescription.deleted_at.is_(None)
    ).first()
    if not jd:
        raise HTTPException(status_code=404, detail="JD not found")
    log_activity(
        db, entity_type="jd", entity_id=jd.id, action="template_overridden",
        actor_id=current["id"],
        payload={"from": body.from_code, "to": body.to_code,
                 "client": body.client, "jd_code": jd.code},
    )
    db.commit()
    return {"ok": True}


@router.put("/{jd_id}/recruiters", response_model=JDOut)
def set_co_recruiters(
    jd_id: str,
    body: JDRecruitersSet,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """Replace the ADDITIONAL recruiters on a requirement. The primary
    recruiter stays on assigned_to_user_id (and is excluded here), so the
    single-recruiter flow is completely unchanged."""
    jd = db.query(JobDescription).filter(
        JobDescription.id == jd_id, JobDescription.deleted_at.is_(None)
    ).first()
    if not jd:
        raise HTTPException(status_code=404, detail="JD not found")
    ids = [u for u in dict.fromkeys(body.user_ids) if u and u != jd.assigned_to_user_id]
    if ids:
        found = {u.id for u in db.query(User).filter(User.id.in_(ids), User.active.is_(True)).all()}
        missing = set(ids) - found
        if missing:
            raise HTTPException(status_code=400, detail=f"Unknown or inactive users: {sorted(missing)}")
    before = {r.user_id for r in db.query(JDRecruiter).filter(JDRecruiter.jd_id == jd_id).all()}
    db.query(JDRecruiter).filter(JDRecruiter.jd_id == jd_id).delete()
    for uid in ids:
        db.add(JDRecruiter(jd_id=jd_id, user_id=uid, added_by_id=current["id"]))
    added = [u for u in ids if u not in before]
    if added:
        notify(
            db, user_ids=added, actor_id=current["id"],
            kind="jd_co_recruiter_added",
            title=f"You're on {jd.code} — {jd.title}",
            body=None,
            entity_type="job_description", entity_id=jd.id,
            also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
            party_targets={"co_recruiters": added},
            email_context=_jd_email_context(db, jd, current["id"]),
        )
    db.commit()
    db.refresh(jd)
    return _to_out(db, jd)


@router.post("/{jd_id}/assign", response_model=JDOut)
def assign_jd(
    jd_id: str, data: JDAssignToUser,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit", min_scope="team")),
):
    """Assign / re-assign the JD to a recruiter. Notifies them in-app + email."""
    # Reassigning is a manager/admin action (min_scope=team), so a recruiter
    # cannot hand off their own JD to someone else and lose visibility.
    jd = db.query(JobDescription).filter(JobDescription.id == jd_id, JobDescription.deleted_at.is_(None)).first()
    if not jd:
        raise HTTPException(status_code=404, detail="JD not found")
    u = db.query(User).filter(User.id == data.user_id, User.active == True).first()  # noqa: E712
    if not u:
        raise HTTPException(status_code=400, detail="User not found or inactive")
    if jd.assigned_to_user_id == u.id:
        # Already theirs — nothing changed, nobody to tell.
        return _to_out(db, jd)
    jd.assigned_to_user_id = u.id
    jd.assigned_at = datetime.now(timezone.utc)
    jd.assigned_by_id = current["id"]
    db.commit()
    db.refresh(jd)
    _notify_assigned(db, jd, current["id"])
    return _to_out(db, jd)


@router.post("/{jd_id}/unassign", response_model=JDOut)
def unassign_jd(
    jd_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("jds", "edit", min_scope="team")),
):
    jd = db.query(JobDescription).filter(JobDescription.id == jd_id, JobDescription.deleted_at.is_(None)).first()
    if not jd:
        raise HTTPException(status_code=404, detail="JD not found")
    jd.assigned_to_user_id = None
    jd.assigned_at = None
    jd.assigned_by_id = None
    db.commit()
    db.refresh(jd)
    return _to_out(db, jd)


# ─── Submissions (candidate × JD) ────────────────────────────────────
@router.get("/{jd_id}/submissions", response_model=List[JDSubmissionOut])
def list_submissions(jd_id: str, db: Session = Depends(get_db), current: dict = Depends(require("jds", "view"))):
    # Confirm caller can see this JD under their scope. If not, return 404
    # rather than leaking submission existence.
    _jd = _jd_or_raise(db, jd_id, current["id"], "view", missing="JD not found")
    rows = (
        db.query(JDAssignment)
        .filter(JDAssignment.jd_id == jd_id, JDAssignment.deleted_at.is_(None))
        .order_by(JDAssignment.submitted_at.desc()).all()
    )
    screens = _screenings_for_jd(db, jd_id, [a.candidate_id for a in rows])
    return [_sub_out(db, a, screens.get(a.candidate_id)) for a in rows]


@router.post("/{jd_id}/duplicate-check", response_model=List[DuplicateMatchOut])
def check_duplicates(
    jd_id: str,
    data: DuplicateCheckRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """Who else looks like this person — called before attaching a profile.
    Reports only; the recruiter decides (2026-08-28: warn, never block,
    and never auto-merge). Enriched with where each match already sits so the
    warning is actionable rather than trivia."""
    jd = _jd_or_raise(db, jd_id, current["id"], "edit", missing="JD not found")

    email, phone, name, sha = data.email, data.phone, data.name, None
    if data.candidate_id:
        c = db.query(Candidate).filter(Candidate.id == data.candidate_id).first()
        if c:
            email = email or c.primary_email
            phone = phone or c.primary_phone
            name = name or c.full_name
            if c.resume_document_id:
                sha = db.query(Document.content_sha256).filter(
                    Document.id == c.resume_document_id,
                ).scalar()

    matches = find_duplicates(
        db, email=email, phone=phone, name=name, resume_sha256=sha,
        exclude_candidate_id=data.candidate_id,
    )
    if not matches:
        return []

    # Which of them are already on THIS requirement, and who put them there —
    # "first submission wins" needs the first submitter's name and date.
    ids = [m.candidate_id for m in matches]
    subs = {
        a.candidate_id: a
        for a in db.query(JDAssignment).filter(
            JDAssignment.jd_id == jd.id,
            JDAssignment.candidate_id.in_(ids),
            JDAssignment.deleted_at.is_(None),
        ).order_by(JDAssignment.submitted_at).all()
    }
    user_names = dict(db.query(User.id, User.name).filter(
        User.id.in_([a.submitted_by_id for a in subs.values() if a.submitted_by_id]),
    ).all()) if subs else {}
    vendor_names = dict(db.query(Candidate.id, Company.name).join(
        Company, Company.id == Candidate.vendor_company_id,
    ).filter(Candidate.id.in_(ids)).all())

    out = []
    for m in matches:
        a = subs.get(m.candidate_id)
        out.append(DuplicateMatchOut(
            **m.as_dict(),
            on_this_jd=a is not None,
            submitted_by_name=user_names.get(a.submitted_by_id) if a else None,
            submitted_at=a.submitted_at if a else None,
            vendor_company_name=vendor_names.get(m.candidate_id),
        ))
    return out


@router.get("/{jd_id}/first-contact", response_model=List[FirstContactOut])
def first_contact(
    jd_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    """Who put each profile forward first on this requirement. When two vendors
    send the same person, this settles it with a timestamp instead of an
    argument (first submission wins)."""
    jd = _jd_or_raise(db, jd_id, current["id"], "view", missing="JD not found")
    cand_ids = [
        r[0] for r in db.query(JDAssignment.candidate_id).filter(
            JDAssignment.jd_id == jd.id, JDAssignment.deleted_at.is_(None),
        ).all()
    ]
    return [FirstContactOut(**fc.as_dict()) for fc in first_contact_ledger(db, jd.id, cand_ids)]


@router.post("/duplicate-dismiss")
def dismiss_duplicate(
    data: DuplicateDismissRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """'Not the same person' — remembered, so the warning stops crying wolf."""
    for cid in (data.candidate_id, data.other_candidate_id):
        if not db.query(Candidate.id).filter(Candidate.id == cid).first():
            raise HTTPException(status_code=404, detail="Candidate not found")
    dismiss_pair(db, data.candidate_id, data.other_candidate_id, current["id"], data.note)
    db.commit()
    return {"ok": True}


@router.post("/{jd_id}/submissions", response_model=JDSubmissionOut)
def create_submission(
    jd_id: str, data: JDSubmissionCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    jd = _jd_or_raise(db, jd_id, current["id"], "edit", missing="JD not found")
    if not db.query(Candidate).filter(Candidate.id == data.candidate_id, Candidate.deleted_at.is_(None)).first():
        raise HTTPException(status_code=404, detail="Candidate not found")

    # Block duplicate active submissions
    existing = db.query(JDAssignment).filter(
        JDAssignment.jd_id == jd_id, JDAssignment.candidate_id == data.candidate_id,
        JDAssignment.deleted_at.is_(None),
        ~JDAssignment.status.in_(("rejected", "withdrawn", "placed")),
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail="Candidate already has an active submission for this JD")

    a = JDAssignment(
        jd_id=jd_id, candidate_id=data.candidate_id,
        notes=data.notes, resume_run_id=data.resume_run_id,
        submitted_by_id=current["id"],
    )
    db.add(a)
    # AUT-17: profile activity is work — keep the freshness signal honest.
    jd.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(a)
    _log_profile(db, a, jd, current["id"], "attached", {"via": "manual"})

    # Notify everyone working / owning this requirement — recruiter, any
    # co-recruiters, and the account manager (client-facing news).
    people = _jd_people(db, jd)
    recipients = list(dict.fromkeys([u for ids in people.values() for u in ids]))
    if recipients:
        cand_name = db.query(Candidate.full_name).filter(Candidate.id == a.candidate_id).scalar()
        ctx = _jd_email_context(db, jd, current["id"])
        ctx["candidate_name"] = cand_name or "A candidate"
        notify(
            db, user_ids=recipients, actor_id=current["id"],
            kind="jd_submission",
            title=f"New candidate on {jd.code}: {cand_name}" if cand_name else f"New candidate on {jd.code}",
            body=None,
            entity_type="job_description", entity_id=jd.id,
            also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
            party_targets=people,
            email_context=ctx,
        )

    return _sub_out(db, a)


# NOTE: both pipeline routes are two-segment paths ("/pipeline/…") so they can
# never be shadowed by the single-segment GET /{jd_id} registered above.
@router.get("/pipeline/list")
def pipeline_list(
    state: str = "all",              # all | in_process | selected (removed rows never appear here)
    limit: int = 500,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    """Every profile across requirements in one list — the recruiter's queue
    ("what do I have in process?") and the manager's oversight/closures view.
    Scope-filtered like the requirements list; the frontend does lens/month/
    recruiter narrowing client-side over one fetch."""
    q = (
        db.query(JDAssignment, JobDescription)
        .join(JobDescription, JDAssignment.jd_id == JobDescription.id)
        .filter(
            JDAssignment.deleted_at.is_(None), JobDescription.deleted_at.is_(None),
            ~JDAssignment.status.in_(("rejected", "withdrawn")),
        )
    )
    q = _scope_jds(q, db, current["id"], "view")
    if state == "in_process":
        q = q.filter(JDAssignment.status.in_(("submitted", "interviewing", "offered")))
    elif state == "selected":
        q = q.filter(JDAssignment.status == "placed")
    rows = q.order_by(JDAssignment.updated_at.desc()).limit(min(limit, 1000)).all()

    cand_ids = {a.candidate_id for a, _ in rows}
    cands = {c.id: c for c in db.query(Candidate).filter(Candidate.id.in_(cand_ids)).all()} if cand_ids else {}
    run_ids = {a.resume_run_id for a, _ in rows if a.resume_run_id}
    runs = {r.id: r for r in db.query(ResumeRun).filter(ResumeRun.id.in_(run_ids)).all()} if run_ids else {}
    user_ids = ({a.submitted_by_id for a, _ in rows if a.submitted_by_id}
                | {j.assigned_to_user_id for _, j in rows if j.assigned_to_user_id})
    users = {u.id: u.name for u in db.query(User).filter(User.id.in_(user_ids)).all()} if user_ids else {}
    comp_ids = {j.client_company_id for _, j in rows if j.client_company_id}
    comps = {c.id: c.name for c in db.query(Company).filter(Company.id.in_(comp_ids)).all()} if comp_ids else {}
    screens = _screenings_for_pairs(db, [(a.jd_id, a.candidate_id) for a, _ in rows])

    return {"rows": [
        {
            "id": a.id, "status": a.status,
            "candidate_id": a.candidate_id,
            "candidate_name": (cands[a.candidate_id].full_name if a.candidate_id in cands else None),
            "candidate_yoe": (cands[a.candidate_id].years_of_experience if a.candidate_id in cands else None),
            "score_pct": (runs[a.resume_run_id].score_pct if a.resume_run_id in runs else None),
            "resume_run_id": a.resume_run_id,
            "candidate_resume_document_id": (cands[a.candidate_id].resume_document_id if a.candidate_id in cands else None),
            "jd_id": j.id, "jd_code": j.code, "jd_title": j.title,
            "client_name": comps.get(j.client_company_id),
            "submitted_at": a.submitted_at, "decided_at": a.decided_at,
            "submitted_by_id": a.submitted_by_id,
            "submitted_by_name": users.get(a.submitted_by_id),
            "recruiter_id": j.assigned_to_user_id,
            "recruiter_name": users.get(j.assigned_to_user_id),
            # AI screening on THIS requirement — advisory, a human decides.
            "screening_id": (screens.get((a.jd_id, a.candidate_id)).id
                             if screens.get((a.jd_id, a.candidate_id)) else None),
            "screening_score": (screens.get((a.jd_id, a.candidate_id)).overall_score
                                if screens.get((a.jd_id, a.candidate_id)) else None),
            "screening_recommendation": (screens.get((a.jd_id, a.candidate_id)).recommendation
                                         if screens.get((a.jd_id, a.candidate_id)) else None),
        }
        for a, j in rows
    ]}


@router.get("/pipeline/history")
def pipeline_history(
    assignment_id: Optional[str] = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    """Profile transition trail. Per-assignment for the row expander (access
    checked via the parent JD's scope); the unfiltered feed is manager
    territory — team scope or above."""
    q = db.query(Activity).filter(Activity.entity_type == "jd_profile")
    if assignment_id:
        a = db.query(JDAssignment).filter(JDAssignment.id == assignment_id).first()
        if not a:
            raise HTTPException(status_code=404, detail="Profile not found")
        _jd_or_raise(db, a.jd_id, current["id"], "view", missing="Profile not found")
        q = q.filter(Activity.entity_id == assignment_id)
    else:
        if get_scope(db, current["id"], "jds", "view") not in ("team", "all"):
            raise HTTPException(status_code=403, detail="Team scope required for the full history feed")
    rows = q.order_by(Activity.created_at.desc()).limit(min(limit, 300)).all()
    actor_ids = {r.actor_id for r in rows if r.actor_id}
    users = {u.id: u.name for u in db.query(User).filter(User.id.in_(actor_ids)).all()} if actor_ids else {}
    return {"rows": [
        {"id": r.id, "action": r.action, "actor_name": users.get(r.actor_id),
         "payload": r.payload or {}, "created_at": r.created_at}
        for r in rows
    ]}


@router.post("/{jd_id}/attach-run", response_model=JDSubmissionOut)
def attach_run(
    jd_id: str, data: JDAttachRun,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """One-gesture attach: a succeeded analyser run becomes an in-process
    profile on the requirement. The candidate row is silently created (or
    deduped by email → phone) from the run's parsed resume — recruiters attach
    screened profiles without ever touching the Candidates module (the product owner's
    two-state simplification, 2026-08-27). Idempotent: re-attaching the same
    person returns the existing active profile."""
    jd = _jd_or_raise(db, jd_id, current["id"], "edit", missing="JD not found")
    run = db.query(ResumeRun).filter(ResumeRun.id == data.run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.status != "succeeded":
        raise HTTPException(status_code=400, detail="Run has not succeeded")

    sr = run.structured_resume or {}
    email = (str(sr.get("email") or "")).strip() or None
    phone = (str(sr.get("phone") or "")).strip() or None
    name = (str(sr.get("name") or "")).strip() or None
    if not name and run.source_cv_filename:
        name = run.source_cv_filename.rsplit(".", 1)[0].replace("_", " ").strip()

    # Parse once — used both to create a new candidate and to backfill an
    # existing one found by dedupe.
    stack: list = []
    sg = sr.get("skills_grouped")
    if isinstance(sg, dict):
        for v in sg.values():
            if isinstance(v, list):
                stack.extend(str(s) for s in v[:20])
    elif isinstance(sg, list):
        for g in sg:
            if isinstance(g, dict) and isinstance(g.get("skills"), list):
                stack.extend(str(s) for s in g["skills"][:20])
            elif isinstance(g, str):
                stack.append(g)
    try:
        yoe = int(float(sr.get("years_experience"))) if sr.get("years_experience") is not None else None
    except (TypeError, ValueError):
        yoe = None
    title = str(sr.get("title") or "").strip() or None
    location = str(sr.get("location") or "").strip() or None

    cand = None
    if email:
        cand = db.query(Candidate).filter(
            Candidate.primary_email.ilike(email), Candidate.deleted_at.is_(None),
        ).first()
    if not cand and phone:
        cand = db.query(Candidate).filter(
            Candidate.primary_phone == phone, Candidate.deleted_at.is_(None),
        ).first()
    if cand:
        # Dedupe hit — fill the parse into EMPTY fields only (capture, never
        # clobber what a human typed). A minimal manually-added profile
        # converges with its analysed self on the next linked run.
        if email and not cand.primary_email:
            cand.primary_email = email
        if phone and not cand.primary_phone:
            cand.primary_phone = phone
        if title and not cand.current_title:
            cand.current_title = title
        if location and not cand.location:
            cand.location = location
        if yoe is not None and cand.years_of_experience is None:
            cand.years_of_experience = yoe
        if stack and not cand.tech_stack:
            cand.tech_stack = stack[:30]
    else:
        cand = Candidate(
            full_name=name or "Unknown profile",
            primary_email=email, primary_phone=phone,
            current_title=title,
            location=location,
            tech_stack=stack[:30] or None,
            years_of_experience=yoe,
            source="resume_analyser",
            owner_id=current["id"], created_by=current["id"],
        )
        db.add(cand)
        db.flush()

    existing = db.query(JDAssignment).filter(
        JDAssignment.jd_id == jd_id, JDAssignment.candidate_id == cand.id,
        JDAssignment.deleted_at.is_(None),
        ~JDAssignment.status.in_(("rejected", "withdrawn")),
    ).first()
    if existing:
        if not existing.resume_run_id:
            existing.resume_run_id = run.id
        if not run.candidate_id:
            run.candidate_id = cand.id
        db.commit()
        return _sub_out(db, existing)

    a = JDAssignment(
        jd_id=jd_id, candidate_id=cand.id,
        resume_run_id=run.id, submitted_by_id=current["id"],
        notes=(f"Attached from analyser · {run.score_pct}% match"
               if run.score_pct is not None else "Attached from analyser"),
    )
    db.add(a)
    if not run.candidate_id:
        run.candidate_id = cand.id
    # AUT-17: profile activity is work — keep the freshness signal honest.
    jd.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(a)
    _log_profile(db, a, jd, current["id"], "attached", {"via": "analyser", "score": run.score_pct})

    people = _jd_people(db, jd)
    recipients = list(dict.fromkeys([u for ids in people.values() for u in ids]))
    if recipients:
        ctx = _jd_email_context(db, jd, current["id"])
        ctx["candidate_name"] = cand.full_name
        notify(
            db, user_ids=recipients, actor_id=current["id"],
            kind="jd_submission",
            title=f"New profile on {jd.code}: {cand.full_name}",
            body=None,
            entity_type="job_description", entity_id=jd.id,
            also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
            party_targets=people,
            email_context=ctx,
        )
    return _sub_out(db, a)


@router.patch("/submissions/{assignment_id}", response_model=JDSubmissionOut)
def update_submission(
    assignment_id: str, data: JDSubmissionUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    a = db.query(JDAssignment).filter(JDAssignment.id == assignment_id, JDAssignment.deleted_at.is_(None)).first()
    if not a:
        raise HTTPException(status_code=404, detail="Submission not found")
    # Caller must be able to edit the parent JD under their scope.
    _jd = _jd_or_raise(db, a.jd_id, current["id"], "edit", missing="Submission not found")
    fields = data.model_dump(exclude_unset=True)
    status_changed = "status" in fields and fields["status"] != a.status
    was_placed = a.status == "placed"
    old_status = a.status
    if status_changed:
        # Stamp decided_at on terminal moves
        if fields["status"] in ("placed", "rejected", "withdrawn"):
            a.decided_at = datetime.now(timezone.utc)
        # Auto-fill the JD once every position is placed (this move included).
        # Multi-position requirements stay open until the last one lands.
        if fields["status"] == "placed":
            jd = db.query(JobDescription).filter(JobDescription.id == a.jd_id).first()
            if jd and jd.status == "open":
                already = _placed_count(db, jd.id)  # excludes this submission (not yet updated)
                if already + 1 >= (jd.positions or 1):
                    jd.status = "filled"
    for k, v in fields.items():
        setattr(a, k, v)
    if status_changed and a.status == "interviewing" and old_status == "submitted":
        # The mirror of the Interviews-page sync: moving a submission to
        # 'interviewing' mints the Interview record (once) so the schedule,
        # feedback and score have somewhere to live.
        from app.models.interview import Interview

        live_iv = (
            db.query(Interview)
            .filter(
                Interview.jd_id == a.jd_id,
                Interview.candidate_id == a.candidate_id,
                Interview.status.in_(("scheduled", "next_round")),
            ).first()
        )
        if live_iv is None:
            jd_for_iv = db.query(JobDescription).filter(JobDescription.id == a.jd_id).first()
            db.add(Interview(
                candidate_id=a.candidate_id,
                jd_id=a.jd_id,
                company_id=jd_for_iv.client_company_id if jd_for_iv else None,
                stage="l1",
                status="scheduled",
                format="virtual",
                created_by=current["id"],
            ))
    if status_changed:
        jd_log = db.query(JobDescription).filter(JobDescription.id == a.jd_id).first()
        if jd_log:
            # AUT-17: a Selected/removed decision is activity on the requirement.
            jd_log.updated_at = datetime.now(timezone.utc)
            action = (
                "selected" if a.status == "placed"
                else "removed" if a.status in ("rejected", "withdrawn")
                else "restored" if old_status in ("rejected", "withdrawn")
                else "moved"
            )
            _log_profile(db, a, jd_log, current["id"], action, {"from": old_status, "to": a.status})

        # Selection is where the recruiter hands off: staffing vendors and our
        # own resources both open a deployment (the RM team runs it from
        # here), recruitment vendors record a commission.
        if a.status == "placed" and not was_placed:
            try:
                from app.services.deployments import on_profile_selected

                on_profile_selected(db, a, current["id"])
            except Exception:
                # A selection must never fail because the engagement follow-up
                # did. The win is the user's action; this is a consequence of
                # it, and a lost deployment row is recoverable by hand.
                log.exception("engagement follow-up failed for assignment %s", a.id)
    if status_changed:
        # Recruiters + account manager hear stage moves — "placed" is the win.
        jd_row = db.query(JobDescription).filter(JobDescription.id == a.jd_id).first()
        # AUT-20: a placed candidate withdrawing/being rejected reopens an
        # auto-filled requirement — a seat is genuinely open again.
        if (
            jd_row and was_placed and a.status in ("withdrawn", "rejected")
            and jd_row.status == "filled"
            and _placed_count(db, jd_row.id) < (jd_row.positions or 1)
        ):
            jd_row.status = "open"
            people_r = _jd_people(db, jd_row)
            reopen_recipients = list(dict.fromkeys([u for ids_ in people_r.values() for u in ids_]))
            if reopen_recipients:
                ctx_r = _jd_email_context(db, jd_row, current["id"])
                ctx_r["status"] = "open"
                notify(
                    db, user_ids=reopen_recipients, actor_id=current["id"],
                    kind="jd_status_changed",
                    title=f"{jd_row.code} reopened — a seat opened up",
                    body=None,
                    entity_type="job_description", entity_id=jd_row.id,
                    also_email=True, email_link_path=f"/admin/jds?id={jd_row.id}",
                    party_targets=people_r, email_context=ctx_r,
                )
        # The UI shows two states, so only the transitions a human can SEE are
        # worth an email (2026-08-27). AUT-19's interview sync moves profiles
        # between submitted/interviewing/offered invisibly — notifying on those
        # trained the team to ignore the channel.
        #   placed              → its own celebratory kind
        #   rejected/withdrawn  → silent (the recruiter did it deliberately)
        #   in-process shuffles → silent
        visible_move = a.status == "placed" and old_status != "placed"
        if jd_row and visible_move:
            people = _jd_people(db, jd_row)
            recipients = list(dict.fromkeys([u for ids_ in people.values() for u in ids_]))
            if recipients:
                cand_name = db.query(Candidate.full_name).filter(Candidate.id == a.candidate_id).scalar()
                ctx = _jd_email_context(db, jd_row, current["id"])
                filled = _placed_count(db, jd_row.id)
                ctx.update({
                    "candidate_name": cand_name or "Candidate",
                    "status": "client selected",
                    "filled": filled,
                    "positions": jd_row.positions or 1,
                })
                notify(
                    db, user_ids=recipients, actor_id=current["id"],
                    kind="jd_profile_selected",
                    title=f"🎉 {cand_name or 'Candidate'} selected by the client on {jd_row.code}",
                    body=None,
                    entity_type="job_description", entity_id=jd_row.id,
                    also_email=True, email_link_path=f"/admin/jds?id={jd_row.id}",
                    party_targets=people, email_context=ctx,
                )
    db.commit()
    db.refresh(a)
    return _sub_out(db, a)


@router.delete("/submissions/{assignment_id}")
def delete_submission(assignment_id: str, db: Session = Depends(get_db), current: dict = Depends(require("jds", "delete"))):
    a = db.query(JDAssignment).filter(JDAssignment.id == assignment_id, JDAssignment.deleted_at.is_(None)).first()
    if not a:
        raise HTTPException(status_code=404, detail="Submission not found")
    _jd = _jd_or_raise(db, a.jd_id, current["id"], "delete", missing="Submission not found")
    a.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True}


# ─── Candidate-side: which JDs is this person on ─────────────────────
@router.get("/by-candidate/{candidate_id}", response_model=List[JDSubmissionOut])
def list_by_candidate(candidate_id: str, db: Session = Depends(get_db), current: dict = Depends(require("candidates", "view"))):
    # Caller must be able to see the candidate under their scope. Otherwise
    # they could enumerate JD submissions for candidates they don't own.
    cand_q = db.query(Candidate).filter(Candidate.id == candidate_id, Candidate.deleted_at.is_(None))
    cand_q = filter_by_scope(
        cand_q, db=db, user_id=current["id"],
        module="candidates", action="view", owner_column=Candidate.owner_id,
    )
    if not cand_q.first():
        raise HTTPException(status_code=404, detail="Candidate not found")
    rows = (
        db.query(JDAssignment)
        .filter(JDAssignment.candidate_id == candidate_id, JDAssignment.deleted_at.is_(None))
        .order_by(JDAssignment.submitted_at.desc()).all()
    )
    return [_sub_out(db, a) for a in rows]
