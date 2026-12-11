"""The Resources roster — training/bench people, their readiness and pipeline.

States: training | bench are the two human judgments (bench entry is mock-
gated in the UI); client_interview and deployed are DERIVED here from live
submissions and deployments, so the roster moves with Talent events and
nobody maintains it by hand.
"""
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func as safunc
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.database import get_db
from app.models.candidate import Candidate
from app.models.deployment import Deployment
from app.models.jd import JDAssignment, JobDescription
from app.models.mock_interview import MockInterview
from app.models.resources import Resource, ResourceEvent, RESOURCE_STATES
from app.models.resume import ResumeRun

router = APIRouter(prefix="/resources", tags=["Resources"])

ACTIVE_SUBMISSION_STATUSES = ("submitted", "interviewing", "offered")


def _derived_state(r: Resource, has_active_deployment: bool, active_submissions: int) -> str:
    if r.excluded_at:
        return "excluded"
    if has_active_deployment:
        return "deployed"
    if active_submissions > 0:
        return "client_interview"
    return r.state


def _roster_rows(db: Session, include_excluded: bool = False) -> list:
    rows = db.query(Resource, Candidate).join(
        Candidate, Resource.candidate_id == Candidate.id
    ).filter(Candidate.deleted_at.is_(None)).all()
    if not rows:
        return []
    cand_ids = [c.id for _, c in rows]

    active_dep_ids: dict = {}
    active_dep = {
        d[0] for d in db.query(Deployment.candidate_id).filter(
            Deployment.candidate_id.in_(cand_ids),
            Deployment.status == "active",
            Deployment.deleted_at.is_(None),
        ).all()
    }
    for dep in db.query(Deployment).filter(
        Deployment.candidate_id.in_(cand_ids),
        Deployment.status == "active", Deployment.deleted_at.is_(None)).all():
        active_dep_ids.setdefault(dep.candidate_id, dep.id)
    subs = dict(
        db.query(JDAssignment.candidate_id, safunc.count()).filter(
            JDAssignment.candidate_id.in_(cand_ids),
            JDAssignment.status.in_(ACTIVE_SUBMISSION_STATUSES),
        ).group_by(JDAssignment.candidate_id).all()
    )
    run_counts = dict(
        db.query(ResumeRun.candidate_id, safunc.count()).filter(
            ResumeRun.candidate_id.in_(cand_ids),
            ResumeRun.status == "succeeded",
        ).group_by(ResumeRun.candidate_id).all()
    )
    # Latest mock per candidate — small roster, one query, pick in python.
    mocks: dict = {}
    for m in db.query(MockInterview).filter(
        MockInterview.candidate_id.in_(cand_ids)
    ).order_by(MockInterview.mock_date.desc()).all():
        mocks.setdefault(m.candidate_id, m)

    out = []
    for r, c in rows:
        if r.excluded_at and not include_excluded:
            continue
        m = mocks.get(c.id)
        out.append({
            "id": r.id,
            "candidate_id": c.id,
            "name": c.full_name,
            "tech_stack": _stack_str(c.tech_stack),
            "expertise": c.expertise,
            "location": c.location,
            "notes": c.notes,
            "years_of_experience": c.years_of_experience,
            "state": _derived_state(r, c.id in active_dep, subs.get(c.id, 0)),
            "stored_state": r.state,
            "state_since": r.state_since.isoformat() if r.state_since else None,
            "days_in_state": (date.today() - r.state_since).days if r.state_since else None,
            "excluded_at": r.excluded_at.isoformat() if r.excluded_at else None,
            "excluded_reason": r.excluded_reason,
            "last_mock": {
                "date": m.mock_date.isoformat() if m.mock_date else None,
                "status": m.status,
                "score": float(m.score) if m.score is not None else None,
                "skill": m.domain_skill,
            } if m else None,
            "active_deployment_id": active_dep_ids.get(c.id),
            "cv_count": run_counts.get(c.id, 0) + (1 if c.resume_document_id else 0),
            "active_submissions": subs.get(c.id, 0),
        })
    return out


@router.get("")
def roster(
    include_excluded: bool = False,
    db: Session = Depends(get_db),
    _: dict = Depends(require("candidates", "view")),
):
    return _roster_rows(db, include_excluded)


def _stack_str(v) -> str:
    """candidates.tech_stack is JSONB list[str]; the UI speaks comma-strings."""
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return v or ""


@router.get("/bench-matches")
def bench_matches(
    jd_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("candidates", "view")),
):
    """Who on the bench fits this Requirement — the shop window between the
    modules. Honest v1: token overlap between the resource's skills/track and
    the JD's required skills + title. No cleverness; a human decides."""
    from app.models.jd import JobDescription

    jd = db.query(JobDescription).filter(JobDescription.id == jd_id, JobDescription.deleted_at.is_(None)).first()
    if not jd:
        raise HTTPException(status_code=404, detail="Requirement not found")
    want = set()
    for src in (jd.required_skills or []):
        want.add(str(src).strip().lower())
    for w in (jd.title or "").replace("/", " ").split():
        if len(w) > 2:
            want.add(w.strip().lower())
    rows = (
        db.query(Resource, Candidate)
        .join(Candidate, Candidate.id == Resource.candidate_id)
        .filter(Resource.excluded_at.is_(None), Resource.state == "bench",
                Candidate.deleted_at.is_(None))
        .all()
    )
    out = []
    for r, c in rows:
        have = set()
        for t in (c.tech_stack or []):
            have.add(str(t).strip().lower())
        if c.expertise:
            for w in c.expertise.replace("&", " ").replace(",", " ").split():
                if len(w) > 2:
                    have.add(w.strip().lower())
        overlap = sorted(h for h in have if any(h in w or w in h for w in want))
        if overlap:
            out.append({
                "resource_id": r.id, "candidate_id": c.id, "name": c.full_name,
                "overlap": overlap[:6],
            })
    out.sort(key=lambda x: -len(x["overlap"]))
    return {"count": len(out), "matches": out[:20]}


@router.get("/pool")
def pool(
    db: Session = Depends(get_db),
    _: dict = Depends(require("candidates", "view")),
):
    """People nobody has started managing — every own/market person without a
    roster row. Vendor-sourced people stay in the Talent pipeline, not here."""
    rostered = {r[0] for r in db.query(Resource.candidate_id).all()}
    rows = db.query(Candidate).filter(
        Candidate.deleted_at.is_(None),
        Candidate.vendor_company_id.is_(None),
    ).order_by(Candidate.created_at.desc()).limit(500).all()
    return [{
        "candidate_id": c.id,
        "name": c.full_name,
        "tech_stack": _stack_str(c.tech_stack),
        "years_of_experience": c.years_of_experience,
        "email": c.primary_email,
        "has_cv": bool(c.resume_document_id),
        "created_at": c.created_at.isoformat(),
    } for c in rows if c.id not in rostered]


class PersonCreate(BaseModel):
    full_name: str
    primary_email: Optional[str] = None
    primary_phone: Optional[str] = None
    tech_stack: Optional[str] = None
    expertise: Optional[str] = None
    location: Optional[str] = None
    notes: Optional[str] = None
    years_of_experience: Optional[int] = None
    start_training: bool = True
    # "bench" lands the person straight on the bench (the Bench Sheet replaces
    # the Google Sheet, where that is how a market profile arrives). The mock
    # gate stays a confirm elsewhere; here the add is event-logged instead.
    state: Optional[str] = None


@router.post("/people")
def create_person(
    data: PersonCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    """One entity: creating a person here IS creating a resource — by default
    they start in Training (uncheck to leave them in the Pool)."""
    if not data.full_name.strip():
        raise HTTPException(status_code=400, detail="A name is required")
    c = Candidate(
        full_name=data.full_name.strip(),
        primary_email=(data.primary_email or "").strip() or None,
        primary_phone=(data.primary_phone or "").strip() or None,
        tech_stack=[t.strip() for t in (data.tech_stack or "").split(",") if t.strip()] or None,
        expertise=(data.expertise or "").strip() or None,
        location=(data.location or "").strip() or None,
        notes=(data.notes or "").strip() or None,
        years_of_experience=data.years_of_experience,
        candidate_type="MR",
    )
    db.add(c)
    db.flush()
    resource_id = None
    state = data.state if data.state in ("training", "bench") else ("training" if data.start_training else None)
    if state:
        r = Resource(candidate_id=c.id, state=state, added_by_id=current["id"])
        db.add(r)
        db.flush()
        db.add(ResourceEvent(
            resource_id=r.id, event="added",
            reason="added via bench sheet" if state == "bench" else None,
            actor_id=current["id"],
        ))
        resource_id = r.id
    db.commit()
    return {"candidate_id": c.id, "resource_id": resource_id}


class PeopleBulkCreate(BaseModel):
    """The paste-from-the-old-sheet door: rows straight onto the bench."""
    rows: list[PersonCreate]


@router.post("/people/bulk")
def create_people_bulk(
    data: PeopleBulkCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    if not data.rows:
        raise HTTPException(status_code=400, detail="Nothing to import")
    if len(data.rows) > 200:
        raise HTTPException(status_code=400, detail="At most 200 rows per paste")
    created = []
    for row in data.rows:
        if not row.full_name.strip():
            continue
        res = create_person(row, db=db, current=current)
        created.append(res)
    return {"created": len(created), "rows": created}


class ResourceAdd(BaseModel):
    candidate_id: str


@router.post("")
def add_resource(
    data: ResourceAdd,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    cand = db.query(Candidate).filter(
        Candidate.id == data.candidate_id, Candidate.deleted_at.is_(None)).first()
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if db.query(Resource).filter(Resource.candidate_id == cand.id).first():
        raise HTTPException(status_code=400, detail=f"{cand.full_name} is already on the roster")
    r = Resource(candidate_id=cand.id, state="training", added_by_id=current["id"])
    db.add(r)
    db.flush()
    db.add(ResourceEvent(resource_id=r.id, event="added", actor_id=current["id"]))
    db.commit()
    return {"id": r.id, "state": r.state}


class ResourceMove(BaseModel):
    state: str  # training | bench
    reason: Optional[str] = None


@router.patch("/{resource_id}")
def move_state(
    resource_id: str,
    data: ResourceMove,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    if data.state not in RESOURCE_STATES:
        raise HTTPException(status_code=400, detail="State must be training or bench")
    r = db.query(Resource).filter(Resource.id == resource_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Not on the roster")
    if r.excluded_at:
        raise HTTPException(status_code=409, detail="Excluded — restore first")
    if r.state == data.state:
        return {"id": r.id, "state": r.state}
    r.state = data.state
    r.state_since = date.today()
    db.add(ResourceEvent(
        resource_id=r.id, event=f"to_{data.state}",
        reason=(data.reason or "").strip() or None, actor_id=current["id"],
    ))
    db.commit()
    return {"id": r.id, "state": r.state}


class ResourceExclude(BaseModel):
    reason: str


@router.post("/{resource_id}/exclude")
def exclude(
    resource_id: str,
    data: ResourceExclude,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    """Quality bar not met (Q6): archived with a reason — reversible, never a
    delete, always in the history."""
    if not data.reason.strip():
        raise HTTPException(status_code=400, detail="A reason is required — the trail depends on it")
    r = db.query(Resource).filter(Resource.id == resource_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Not on the roster")
    from datetime import datetime, timezone
    r.excluded_at = datetime.now(timezone.utc)
    r.excluded_reason = data.reason.strip()
    db.add(ResourceEvent(resource_id=r.id, event="excluded", reason=data.reason.strip(), actor_id=current["id"]))
    db.commit()
    return {"id": r.id, "excluded": True}


@router.post("/{resource_id}/restore")
def restore(
    resource_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    r = db.query(Resource).filter(Resource.id == resource_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Not on the roster")
    r.excluded_at = None
    r.excluded_reason = None
    r.state = "training"  # back through the quality gate, not straight to bench
    r.state_since = date.today()
    db.add(ResourceEvent(resource_id=r.id, event="restored", actor_id=current["id"]))
    db.commit()
    return {"id": r.id, "state": r.state}


@router.get("/{resource_id}/profile")
def profile(
    resource_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("candidates", "view")),
):
    """Everything the drawer shows: identity, mocks, CVs, submissions,
    deployments, and the lifecycle trail."""
    r = db.query(Resource).filter(Resource.id == resource_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Not on the roster")
    c = db.query(Candidate).filter(Candidate.id == r.candidate_id).first()

    mocks = db.query(MockInterview).filter(
        MockInterview.candidate_id == r.candidate_id
    ).order_by(MockInterview.mock_date.desc()).limit(20).all()
    runs = db.query(ResumeRun).filter(
        ResumeRun.candidate_id == r.candidate_id,
        ResumeRun.status == "succeeded",
    ).order_by(ResumeRun.created_at.desc()).limit(20).all()
    subs = db.query(JDAssignment, JobDescription).join(
        JobDescription, JDAssignment.jd_id == JobDescription.id
    ).filter(JDAssignment.candidate_id == r.candidate_id).order_by(
        JDAssignment.created_at.desc()).limit(20).all()
    deps = db.query(Deployment).filter(
        Deployment.candidate_id == r.candidate_id,
        Deployment.deleted_at.is_(None),
    ).order_by(Deployment.created_at.desc()).all()
    events = db.query(ResourceEvent).filter(
        ResourceEvent.resource_id == r.id
    ).order_by(ResourceEvent.created_at.desc()).limit(30).all()

    return {
        "resource": {
            "id": r.id, "state": r.state,
            "state_since": r.state_since.isoformat() if r.state_since else None,
            "excluded_at": r.excluded_at.isoformat() if r.excluded_at else None,
            "excluded_reason": r.excluded_reason,
        },
        "candidate": {
            "id": c.id, "name": c.full_name, "tech_stack": _stack_str(c.tech_stack),
            "primary_email": c.primary_email, "primary_phone": c.primary_phone,
            "expertise": c.expertise, "location": c.location,
            "years_of_experience": c.years_of_experience,
            "resume_document_id": c.resume_document_id,
        } if c else None,
        "mocks": [{
            "id": m.id, "date": m.mock_date.isoformat() if m.mock_date else None,
            "skill": m.domain_skill, "status": m.status,
            "score": float(m.score) if m.score is not None else None,
        } for m in mocks],
        "cv_runs": [{
            "id": x.id, "created_at": x.created_at.isoformat(),
            "score_pct": x.score_pct, "template_id": x.template_id,
        } for x in runs],
        "submissions": [{
            "id": a.id, "jd_id": jd.id, "jd_code": jd.code, "jd_title": jd.title,
            "status": a.status, "resume_run_id": a.resume_run_id,
            "created_at": a.created_at.isoformat(),
        } for a, jd in subs],
        "deployments": [{
            "id": d.id, "status": d.status, "origin": d.origin,
            "billing_start": d.billing_start.isoformat() if d.billing_start else None,
            "billing_end": d.billing_end.isoformat() if d.billing_end else None,
        } for d in deps],
        "events": [{
            "event": e.event, "reason": e.reason,
            "created_at": e.created_at.isoformat(),
        } for e in events],
    }


def send_idle_digest(db: Session) -> dict:
    """Monday: one email to the people who run the bench — who is sellable but
    idle, and who is stalled in training. Silence when there is nothing."""
    from datetime import timedelta
    from app.models.permission import Profile
    from app.models.user import User
    from app.services.notifications import notify

    rows = _roster_rows(db)
    idle = [r for r in rows if r["state"] == "bench" and r["active_submissions"] == 0]
    stalled = [
        r for r in rows
        if r["state"] == "training" and (r["days_in_state"] or 0) > 30
        and (not r["last_mock"] or not r["last_mock"]["date"]
             or date.fromisoformat(r["last_mock"]["date"]) < date.today() - timedelta(days=30))
    ]
    if not idle and not stalled:
        return {"sent": 0, "reason": "nothing idle or stalled"}

    admin_pid = db.query(Profile.id).filter(Profile.name == "Administrator").scalar()
    targets = [u[0] for u in db.query(User.id).filter(
        User.profile_id == admin_pid, User.active.is_(True)).all()] if admin_pid else []
    if not targets:
        return {"sent": 0, "reason": "no recipients"}

    parts = []
    if idle:
        parts.append(f"{len(idle)} sellable but idle: " + ", ".join(r["name"] for r in idle[:8]))
    if stalled:
        parts.append(f"{len(stalled)} stalled in training (30d+, no recent mock): "
                     + ", ".join(r["name"] for r in stalled[:8]))
    detail = " · ".join(parts)
    sent = notify(
        db, user_ids=targets, actor_id=None,
        kind="resource_idle_digest",
        title=f"Bench this week: {len(idle)} idle · {len(stalled)} stalled",
        body=detail,
        also_email=True,
        party_targets={"employee": targets},
        email_context={"detail": detail, "resource_name": ""},
        email_link_path="/admin/resources",
        email_dedupe_key=f"resource-idle:{date.today().isoformat()}",
        in_app_dedupe_window_hours=24,
        bd_copy=False,
    )
    db.commit()
    return {"sent": sent, "idle": len(idle), "stalled": len(stalled)}


# ── Clone from People ────────────────────────────────────────────────────────
# An employee you already have shouldn't be retyped to reach the bench. The
# clone pre-fills the same Candidate + Resource the manual flow creates, with
# a provenance link (candidates.user_id) that makes it idempotent.

@router.get("/clone-check")
def clone_check(
    user_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("candidates", "view")),
):
    """What cloning this person would meet: already cloned (blocked), or an
    existing candidate with their email (offer link instead of a twin)."""
    from app.models.user import User as _User
    u = db.query(_User).filter(_User.id == user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="Person not found")
    existing = db.query(Candidate).filter(Candidate.user_id == user_id).first()
    if existing:
        r = db.query(Resource).filter(Resource.candidate_id == existing.id).first()
        return {"already": {"candidate_id": existing.id,
                            "resource_id": r.id if r else None,
                            "state": r.state if r else None}}
    matches = []
    if u.email:
        rows = (db.query(Candidate)
                  .filter(safunc.lower(Candidate.primary_email) == u.email.lower(),
                          Candidate.user_id.is_(None)).limit(3).all())
        matches = [{"id": c.id, "name": c.full_name} for c in rows]
    return {"already": None, "matches": matches}


class CloneBody(BaseModel):
    user_id: str
    state: str = "training"            # training | bench
    link_candidate_id: str | None = None


@router.post("/clone-from-person")
def clone_from_person(
    data: CloneBody,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    from app.models.user import User as _User
    if data.state not in ("training", "bench"):
        raise HTTPException(status_code=400, detail="state must be training or bench")
    u = db.query(_User).filter(_User.id == data.user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="Person not found")
    if db.query(Candidate).filter(Candidate.user_id == u.id).first():
        raise HTTPException(status_code=409, detail="Already in Resources")

    if data.link_candidate_id:
        c = db.query(Candidate).filter(Candidate.id == data.link_candidate_id).first()
        if not c:
            raise HTTPException(status_code=404, detail="Candidate not found")
        c.user_id = u.id               # the hired-through-the-pipeline case
    else:
        expertise_bits = [b for b in (u.designation, u.department) if b]
        c = Candidate(
            full_name=u.name or u.email or "—",
            primary_email=u.email, primary_phone=getattr(u, "phone", None),
            location=getattr(u, "location", None),
            expertise=f"Internal — {', '.join(expertise_bits)}" if expertise_bits else "Internal",
            candidate_type="MR", user_id=u.id,
        )
        db.add(c)
        db.flush()

    r = db.query(Resource).filter(Resource.candidate_id == c.id).first()
    if r is None:
        r = Resource(candidate_id=c.id, state=data.state, added_by_id=current["id"])
        db.add(r)
        db.flush()
        db.add(ResourceEvent(resource_id=r.id, event="added",
                             reason=f"cloned from People ({u.name})",
                             actor_id=current["id"]))
    db.commit()
    return {"candidate_id": c.id, "resource_id": r.id, "state": r.state,
            "linked": bool(data.link_candidate_id)}
