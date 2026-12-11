"""HR/admin onboarding management + candidate-self endpoints."""
from datetime import date, datetime, timezone, timedelta
from html import escape as _esc
from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.jwt import (
    get_current_user, require_admin, require_non_candidate,
)
from app.auth.permissions import require
from app.auth.password import hash_password
from app.config import get_settings
from app.models.user import User
from app.models.permission import Profile
from app.models.onboarding import (
    Onboarding, OnboardingDocTemplate, OnboardingDocument, OnboardingStep,
    CandidateInviteToken, OnboardingSignature, KycVideo, FaceMatchResult,
)
from app.schemas.onboarding import (
    OnboardingInvite, OffboardingInitiate, OnboardingUpdate, OnboardingOut, OnboardingDecision,
    OnboardingListRequest, OnboardingStepOut, BgvUpdate,
    DocumentRegister, DocumentReview, DocumentOut, ChecklistItem, DocTemplateOut,
    InviteAccept, InviteVerify, InviteVerifyOut,
    SignPrepareRequest, SignPrepareOut, SignSubmitRequest, SignSubmitOut,
    OnboardingSignatureOut,
    SigningInputsOut, SigningInputsUpdate,
    KycPresignRequest, KycPresignOut, KycSubmitRequest, KycReviewRequest,
    KycVideoOut, KycStatusOut,
    FaceMatchRunRequest, FaceMatchOverrideRequest, FaceMatchResultOut,
)
from app.services.onboarding import (
    make_invite_token, consume_invite_token, transition_status, log_step,
    upload_document, review_document, update_bgv, decide_onboarding,
    maybe_advance_after_doc_change, INVITE_TTL_DAYS,
)
from app.services.notifications import notify
from app.services.activity import log as log_activity


settings = get_settings()

def _ob_ctx(db: Session, ob, current: dict, **extra) -> dict:
    """Placeholder values for onboarding_* templates."""
    employee = db.query(User.name).filter(User.id == ob.candidate_user_id).scalar() if ob.candidate_user_id else None
    ctx = {"employee_name": employee or "Candidate", "actor_name": person(current.get("name")),
           "status": status_label(ob.status), "document": "", "note": ""}
    ctx.update({k: (v or "") for k, v in extra.items()})
    return ctx

router = APIRouter(prefix="/onboarding", tags=["Onboarding"])


# ─── Helpers ──────────────────────────────────────────────────────────
def _ob_out(
    db: Session, ob: Onboarding,
    *,
    kyc_status: Optional[str] = None,
    face_match_decision: Optional[str] = None,
) -> OnboardingOut:
    cu = db.query(User).filter(User.id == ob.candidate_user_id).first()
    # HR owner is exposed so the candidate dashboard can show a personalised
    # "message your HR" contact strip instead of a hard-coded mailbox.
    hr_owner = (
        db.query(User).filter(User.id == ob.hr_owner_id).first()
        if ob.hr_owner_id else None
    )
    return OnboardingOut(
        id=ob.id, candidate_user_id=ob.candidate_user_id,
        candidate_name=cu.name if cu else None,
        candidate_email=cu.email if cu else None,
        hr_owner_id=ob.hr_owner_id,
        hr_owner_name=hr_owner.name if hr_owner else None,
        hr_owner_email=hr_owner.email if hr_owner else None,
        kind=ob.kind, role_title=ob.role_title, department=ob.department,
        start_date=ob.start_date, last_working_day=ob.last_working_day, location=ob.location,
        phone=ob.phone,
        status=ob.status, bgv_status=ob.bgv_status,
        invited_at=ob.invited_at, started_at=ob.started_at,
        docs_submitted_at=ob.docs_submitted_at, completed_at=ob.completed_at,
        due_date=ob.due_date, notes=ob.notes,
        custom_fields=ob.custom_fields or {},
        created_at=ob.created_at, updated_at=ob.updated_at,
        kyc_status=kyc_status,
        face_match_decision=face_match_decision,
    )


def _load_id_rollups(
    db: Session, onboarding_ids: list[str],
) -> tuple[Dict[str, str], Dict[str, str]]:
    """Batch-load the latest KYC status + face-match decision per onboarding.
    Returns (kyc_by_id, face_match_by_id). Both maps may be partial — missing
    keys mean the candidate hasn't completed that step yet.

    Face-match keys collapse to a single string the UI can map to a tag:
      • match / mismatch / indeterminate — model's last call, no HR override
      • hr_match / hr_mismatch — HR override present
    """
    if not onboarding_ids:
        return {}, {}

    kyc_rows = (
        db.query(KycVideo.onboarding_id, KycVideo.status, KycVideo.captured_at)
        .filter(KycVideo.onboarding_id.in_(onboarding_ids))
        .order_by(KycVideo.captured_at.desc())
        .all()
    )
    kyc_by_id: Dict[str, str] = {}
    for ob_id, status, _ in kyc_rows:
        # First (most-recent) row per onboarding wins.
        kyc_by_id.setdefault(ob_id, status)

    fm_rows = (
        db.query(
            FaceMatchResult.onboarding_id,
            FaceMatchResult.decision,
            FaceMatchResult.hr_override,
            FaceMatchResult.created_at,
        )
        .filter(
            FaceMatchResult.onboarding_id.in_(onboarding_ids),
            FaceMatchResult.current == True,  # noqa: E712
        )
        .order_by(FaceMatchResult.created_at.desc())
        .all()
    )
    fm_by_id: Dict[str, str] = {}
    for ob_id, decision, hr_override, _ in fm_rows:
        if ob_id in fm_by_id:
            continue
        if hr_override == "match":
            fm_by_id[ob_id] = "hr_match"
        elif hr_override == "mismatch":
            fm_by_id[ob_id] = "hr_mismatch"
        else:
            fm_by_id[ob_id] = decision
    return kyc_by_id, fm_by_id


def _doc_out(d: OnboardingDocument, t: Optional[OnboardingDocTemplate] = None) -> DocumentOut:
    return DocumentOut(
        id=d.id, onboarding_id=d.onboarding_id, template_id=d.template_id,
        template_code=t.code if t else None, template_name=t.name if t else None,
        version=d.version, current=d.current,
        s3_key=d.s3_key, filename=d.filename, content_type=d.content_type, size=d.size,
        uploaded_by_id=d.uploaded_by_id, uploaded_at=d.uploaded_at,
        status=d.status, reviewer_id=d.reviewer_id, review_note=d.review_note,
        reviewed_at=d.reviewed_at, candidate_note=d.candidate_note,
        custom_fields=d.custom_fields or {},
    )


def _can_view(current: dict, ob: Onboarding) -> bool:
    if current["is_admin"]:
        return True
    if current["profile_name"] == "Manager":  # HR is "manager" role in this app
        return True
    if current["id"] == ob.candidate_user_id:
        return True
    return False


# ─── Invite flow (HR creates candidate + onboarding) ──────────────────
@router.post("/invite", response_model=OnboardingOut)
def invite(
    data: OnboardingInvite,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "create")),
):
    """Creates a candidate user (role=candidate, no password), an onboarding row,
    and an invite token. Returns the onboarding. The frontend gets back enough
    to show / share the invite link; if `send_email` is set we also dispatch
    via the HR's connected Gmail (best-effort)."""
    email = data.email.lower()
    candidate_profile = db.query(Profile).filter(
        Profile.name == "Candidate", Profile.is_system.is_(True),
    ).first()
    cand_pid = candidate_profile.id if candidate_profile else None
    existing = db.query(User).filter(User.email == email).first()
    if existing:
        if existing.profile_id != cand_pid:
            raise HTTPException(status_code=400, detail="A non-candidate user already has that email")
        # Reuse candidate user — just create a fresh onboarding if none exists
        candidate = existing
    else:
        # Random temporary password — they'll set their own via the invite link
        import secrets
        candidate = User(
            email=email, name=data.name, profile_id=cand_pid,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            active=True,
        )
        db.add(candidate)
        db.flush()
    if data.project_ids:
        from app.services.project_allocation import allocate_projects
        allocate_projects(db, candidate.id, data.project_ids, current["id"])

    if db.query(Onboarding).filter(
        Onboarding.candidate_user_id == candidate.id,
        Onboarding.kind == "onboarding",
        Onboarding.deleted_at.is_(None),
    ).first():
        raise HTTPException(status_code=400, detail="That candidate already has an onboarding in flight")

    ob = Onboarding(
        candidate_user_id=candidate.id,
        hr_owner_id=current["id"],
        kind="onboarding",
        role_title=data.role_title, department=data.department,
        start_date=data.start_date, location=data.location, due_date=data.due_date,
        phone=data.phone,
        status="invited",
        invited_at=datetime.now(timezone.utc),
        custom_fields=data.custom_fields or {},
    )
    db.add(ob)
    db.flush()
    log_step(db, ob.id, "created", current["id"])
    log_step(db, ob.id, "invited", current["id"], note=f"Invite sent to {email}")

    tok = make_invite_token(db, candidate.id, ob.id)
    db.commit()
    db.refresh(ob)

    # Send invite via SES (transactional). HR's Gmail OAuth is reserved for
    # user-composed mail to leads/cadences — we don't borrow their identity for
    # system invites. Falls through quietly if SES isn't configured.
    invite_link = f"{settings.frontend_url}/onboarding/accept?token={tok.token}"
    if data.send_email:
        from app.services.email_outbox import queue_email
        from app.services.invite_emails import build_invite_email
        subject, html, text = build_invite_email(
            kind="onboarding_invite", name=data.name, invite_link=invite_link,
            expires_days=INVITE_TTL_DAYS,
            inviter_name=current.get("name"), inviter_email=current.get("email"),
        )
        try:
            queue_email(
                db, kind="onboarding_invite", to_email=email,
                subject=subject, html=html, text=text,
                reply_to=current.get("email"), from_name=f"{current.get('name') or 'Acme Software'} · Acme Software",
            )
            db.commit()
        except Exception as e:
            # A queue failure shouldn't break the invite creation. The link is
            # still in the audit log.
            log_step(db, ob.id, "edited", current["id"],
                     note=f"Invite email NOT queued: {e}. Share the link manually: {invite_link}")
            db.commit()

    return _ob_out(db, ob)


@router.post("/offboarding/initiate", response_model=OnboardingOut)
def initiate_offboarding(
    data: OffboardingInitiate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "create")),
):
    """Start an offboarding for an existing employee. The user already has an
    account, so no invite token is needed — they sign in normally and see the
    offboarding checklist on the same /onboarding page (kind='offboarding')."""
    user = db.query(User).filter(User.id == data.user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    cand_profile = db.query(Profile).filter(
        Profile.name == "Candidate", Profile.is_system.is_(True),
    ).first()
    if cand_profile and user.profile_id == cand_profile.id:
        raise HTTPException(status_code=400, detail="Cannot offboard a candidate — they aren't onboarded yet")

    if db.query(Onboarding).filter(
        Onboarding.candidate_user_id == user.id,
        Onboarding.kind == "offboarding",
        Onboarding.deleted_at.is_(None),
    ).first():
        raise HTTPException(status_code=400, detail="That employee already has an offboarding in flight")

    ob = Onboarding(
        candidate_user_id=user.id,
        hr_owner_id=current["id"],
        kind="offboarding",
        last_working_day=data.last_working_day,
        notes=data.notes,
        status="started",  # employee already exists; skip "invited"
        invited_at=datetime.now(timezone.utc),
        started_at=datetime.now(timezone.utc),
        custom_fields=data.custom_fields or {},
    )
    db.add(ob)
    db.flush()
    log_step(db, ob.id, "created", current["id"], note="Offboarding initiated")
    log_step(db, ob.id, "started", current["id"])
    db.commit()
    db.refresh(ob)

    notify(
        db, user_ids=[user.id], actor_id=current["id"],
        kind="offboarding_started",
        title="Your offboarding has started",
        body="The exit checklist on your dashboard walks you through what's needed.",
        entity_type="onboarding", entity_id=ob.id,
        also_email=True, email_link_path="/admin/my-offboarding",
        email_context=_ob_ctx(db, ob, current),
    )
    return _ob_out(db, ob)


@router.post("/invite/verify", response_model=InviteVerifyOut)
def verify_invite(data: InviteVerify, db: Session = Depends(get_db)):
    """Public endpoint — used by the candidate's accept-invite page to confirm
    the token is valid before they set a password."""
    tok = db.query(CandidateInviteToken).filter(CandidateInviteToken.token == data.token).first()
    if not tok:
        raise HTTPException(status_code=404, detail="Invalid invite token")
    if tok.consumed_at is not None:
        raise HTTPException(status_code=400, detail="This invite has already been used. Sign in normally.")
    if tok.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="This invite has expired — ask HR for a new link.")
    user = db.query(User).filter(User.id == tok.candidate_user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Candidate not found")
    return InviteVerifyOut(
        candidate_email=user.email, candidate_name=user.name,
        onboarding_id=tok.onboarding_id, expires_at=tok.expires_at,
    )


@router.post("/invite/accept")
def accept_invite(data: InviteAccept, db: Session = Depends(get_db)):
    """Public endpoint — candidate sets their password and is logged in."""
    try:
        tok = consume_invite_token(db, data.token)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    user = db.query(User).filter(User.id == tok.candidate_user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Candidate not found")
    user.password_hash = hash_password(data.new_password)
    ob = db.query(Onboarding).filter(Onboarding.id == tok.onboarding_id).first()
    if ob and ob.status == "invited":
        transition_status(db, ob, "started", user.id)
    db.commit()

    from app.auth.jwt import create_access_token, create_refresh_token
    from app.models.user import RefreshToken
    refresh = create_refresh_token(user.id)
    db.add(RefreshToken(
        user_id=user.id, token=refresh,
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days),
    ))
    db.commit()
    return {
        "access_token": create_access_token(user.id),
        "refresh_token": refresh,
        "user": {"id": user.id, "email": user.email, "name": user.name},
    }


# ─── HR list / detail / mutation ──────────────────────────────────────
@router.post("/list", response_model=List[OnboardingOut])
def list_onboardings(
    body: OnboardingListRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "view")),
):
    q = db.query(Onboarding).filter(Onboarding.deleted_at.is_(None))
    if body.kind:
        q = q.filter(Onboarding.kind == body.kind)
    hr_id = body.hr_owner_id
    if hr_id == "me":
        hr_id = current["id"]
    if hr_id:
        q = q.filter(Onboarding.hr_owner_id == hr_id)
    if body.status:
        q = q.filter(Onboarding.status.in_(body.status))
    if body.bgv_status:
        q = q.filter(Onboarding.bgv_status.in_(body.bgv_status))
    if body.only_overdue:
        today = date.today()
        q = q.filter(
            Onboarding.due_date.isnot(None),
            Onboarding.due_date < today,
            ~Onboarding.status.in_(("completed", "rejected", "withdrawn")),
        )
    rows = q.order_by(Onboarding.created_at.desc()).offset(body.offset).limit(body.limit).all()
    # Batch-load identity rollups so the admin list can show KYC / face-match
    # status without an N+1 of per-row fetches.
    kyc_by_id, fm_by_id = _load_id_rollups(db, [r.id for r in rows])
    return [
        _ob_out(db, ob,
                kyc_status=kyc_by_id.get(ob.id),
                face_match_decision=fm_by_id.get(ob.id))
        for ob in rows
    ]


# ─── Candidate self ───────────────────────────────────────────────────
# IMPORTANT: routes with literal path segments must be declared BEFORE the
# `/{onboarding_id}` catch-all, otherwise FastAPI matches them as ids.
@router.get("/me", response_model=Optional[OnboardingOut])
def my_onboarding(
    kind: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Returns the current user's onboarding (or offboarding if kind='offboarding').

    Defaults: candidates always get their onboarding; everyone else defaults to
    their offboarding, since members rarely have a stale onboarding still open."""
    q = db.query(Onboarding).filter(
        Onboarding.candidate_user_id == current["id"], Onboarding.deleted_at.is_(None),
    )
    if kind:
        q = q.filter(Onboarding.kind == kind)
    elif current["is_candidate"]:
        q = q.filter(Onboarding.kind == "onboarding")
    else:
        q = q.filter(Onboarding.kind == "offboarding")
    ob = q.first()
    return _ob_out(db, ob) if ob else None


# ─── Reports ──────────────────────────────────────────────────────────
@router.get("/reports/funnel")
def report_funnel(db: Session = Depends(get_db), _: dict = Depends(require("onboarding", "view"))):
    from sqlalchemy import func
    rows = (
        db.query(Onboarding.status, func.count(Onboarding.id))
        .filter(Onboarding.deleted_at.is_(None))
        .group_by(Onboarding.status).all()
    )
    return [{"status": s, "count": c} for s, c in rows]


@router.get("/reports/per-hr")
def report_per_hr(db: Session = Depends(get_db), _: dict = Depends(require("onboarding", "view"))):
    from sqlalchemy import func
    rows = (
        db.query(Onboarding.hr_owner_id, Onboarding.status, func.count(Onboarding.id))
        .filter(Onboarding.deleted_at.is_(None))
        .group_by(Onboarding.hr_owner_id, Onboarding.status).all()
    )
    return [{"hr_owner_id": h, "status": s, "count": c} for h, s, c in rows]


@router.get("/reports/stuck")
def report_stuck(
    days: int = 7,
    db: Session = Depends(get_db),
    _: dict = Depends(require("onboarding", "view")),
):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    rows = db.query(Onboarding).filter(
        Onboarding.deleted_at.is_(None),
        Onboarding.updated_at < cutoff,
        ~Onboarding.status.in_(("completed", "rejected", "withdrawn")),
    ).order_by(Onboarding.updated_at).all()
    return [_ob_out(db, ob) for ob in rows]


@router.get("/reports/bgv")
def report_bgv(db: Session = Depends(get_db), _: dict = Depends(require("onboarding", "view"))):
    from sqlalchemy import func
    rows = (
        db.query(Onboarding.bgv_status, func.count(Onboarding.id))
        .filter(Onboarding.deleted_at.is_(None))
        .group_by(Onboarding.bgv_status).all()
    )
    return [{"bgv_status": s, "count": c} for s, c in rows]


@router.get("/{onboarding_id}", response_model=OnboardingOut)
def get_ob(onboarding_id: str, db: Session = Depends(get_db), current: dict = Depends(get_current_user)):
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if not _can_view(current, ob):
        raise HTTPException(status_code=403, detail="Forbidden")
    return _ob_out(db, ob)


@router.patch("/{onboarding_id}", response_model=OnboardingOut)
def update_ob(
    onboarding_id: str, data: OnboardingUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "edit")),
):
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    fields = data.model_dump(exclude_unset=True)
    cf_patch = fields.pop("custom_fields", None)
    before = {k: getattr(ob, k) for k in fields.keys() if hasattr(ob, k)}
    for k, v in fields.items():
        setattr(ob, k, v)
    after = {k: getattr(ob, k) for k in fields.keys() if hasattr(ob, k)}
    diff = {k: {"before": before[k], "after": after[k]} for k in before if before[k] != after[k]}
    if cf_patch is not None:
        existing = dict(ob.custom_fields or {})
        for k, v in cf_patch.items():
            if v is None:
                existing.pop(k, None)
            else:
                existing[k] = v
        ob.custom_fields = existing
        flag_modified(ob, "custom_fields")
        diff["custom_fields"] = {"changed": True}
    if diff:
        log_step(db, ob.id, "edited", current["id"], diff=diff)
    db.commit()
    db.refresh(ob)
    return _ob_out(db, ob)


@router.post("/{onboarding_id}/decide", response_model=OnboardingOut)
def decide(
    onboarding_id: str, data: OnboardingDecision,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "edit")),
):
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if data.action == "reopen" and not current["is_admin"]:
        raise HTTPException(status_code=403, detail="Only admins can reopen onboardings")
    try:
        decide_onboarding(
            db, ob, actor_id=current["id"], action=data.action, note=data.note,
            force=data.force,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    db.refresh(ob)
    notify(
        db, user_ids=[ob.candidate_user_id], actor_id=current["id"],
        kind="onboarding_status_changed",
        title=f"Onboarding: {status_label(ob.status)}",
        body=data.note,
        entity_type="onboarding", entity_id=ob.id,
        email_context=_ob_ctx(db, ob, current, note=data.note),
    )
    return _ob_out(db, ob)


@router.post("/{onboarding_id}/bgv", response_model=OnboardingOut)
def bgv(
    onboarding_id: str, data: BgvUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "edit")),
):
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    update_bgv(db, ob, actor_id=current["id"], new_status=data.bgv_status, note=data.note)
    db.commit()
    db.refresh(ob)
    return _ob_out(db, ob)


@router.get("/{onboarding_id}/steps", response_model=List[OnboardingStepOut])
def steps(onboarding_id: str, db: Session = Depends(get_db), current: dict = Depends(get_current_user)):
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if not _can_view(current, ob):
        raise HTTPException(status_code=403, detail="Forbidden")
    rows = db.query(OnboardingStep).filter(
        OnboardingStep.onboarding_id == onboarding_id,
    ).order_by(OnboardingStep.created_at).all()
    return [
        OnboardingStepOut(
            id=s.id, onboarding_id=s.onboarding_id, step=s.step, actor_id=s.actor_id,
            note=s.note, diff=s.diff or {}, snapshot=s.snapshot, created_at=s.created_at,
        )
        for s in rows
    ]


# ─── Documents ────────────────────────────────────────────────────────
@router.get("/{onboarding_id}/checklist", response_model=List[ChecklistItem])
def checklist(onboarding_id: str, db: Session = Depends(get_db), current: dict = Depends(get_current_user)):
    """Combined view: every active template + the candidate's current upload state.
    Candidates use this for their dashboard; HR uses it for review.
    """
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if not _can_view(current, ob):
        raise HTTPException(status_code=403, detail="Forbidden")

    templates = db.query(OnboardingDocTemplate).filter(
        OnboardingDocTemplate.active == True,  # noqa: E712
        OnboardingDocTemplate.kind == ob.kind,
    ).order_by(OnboardingDocTemplate.order, OnboardingDocTemplate.name).all()
    docs = db.query(OnboardingDocument).filter(OnboardingDocument.onboarding_id == ob.id).all()
    by_template: dict[str, list[OnboardingDocument]] = {}
    for d in docs:
        by_template.setdefault(d.template_id, []).append(d)

    items: list[ChecklistItem] = []
    for t in templates:
        # Candidates don't see HR-uploaded templates that haven't been uploaded yet
        if current["is_candidate"] and t.hr_uploaded:
            existing = by_template.get(t.id, [])
            if not existing:
                continue
        rows = sorted(by_template.get(t.id, []), key=lambda d: d.uploaded_at, reverse=True)
        current_rows = [d for d in rows if d.current]
        history = [d for d in rows if not d.current]

        # For Jinja-backed signable templates, surface whether HR has filled
        # the required inputs yet. Anything else stays True so non-signable
        # rows don't get a misleading "Waiting on HR" badge.
        ready = True
        missing: list[str] = []
        can_fill = False
        if t.inapp_signable:
            from app.services.signing_templates import (
                get_schema, missing_required, all_missing_are_candidate_fillable,
            )
            if get_schema(t.code) is not None:
                saved = (ob.signing_doc_inputs or {}).get(t.code, {})
                missing = missing_required(t.code, saved)
                ready = not missing
                if not ready:
                    can_fill = all_missing_are_candidate_fillable(t.code, saved)

        items.append(ChecklistItem(
            template=DocTemplateOut.model_validate(t, from_attributes=True),
            current_document=_doc_out(current_rows[0], t) if current_rows else None,
            current_documents=[_doc_out(d, t) for d in current_rows],
            history=[_doc_out(h, t) for h in history],
            ready_to_sign=ready,
            missing_required=missing,
            candidate_can_fill=can_fill,
        ))
    return items


@router.post("/{onboarding_id}/documents", response_model=DocumentOut)
def register_document(
    onboarding_id: str, data: DocumentRegister,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Called after the client uploads to S3 via presigned PUT."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    is_candidate = current["id"] == ob.candidate_user_id
    is_hr = current["profile_name"] in ("Administrator", "Manager")
    if not (is_candidate or is_hr):
        raise HTTPException(status_code=403, detail="Forbidden")

    template = db.query(OnboardingDocTemplate).filter(
        OnboardingDocTemplate.id == data.template_id,
        OnboardingDocTemplate.active == True,  # noqa: E712
    ).first()
    if not template:
        raise HTTPException(status_code=404, detail="Template not found or inactive")

    # HR-only templates may only be uploaded by HR (admin/manager)
    if template.hr_uploaded and not is_hr:
        raise HTTPException(status_code=403, detail="This document is uploaded by HR")
    # Outbound templates (HR shares, candidate counter-signs and re-uploads):
    # both can upload — first the HR uploads the unsigned doc, candidate replaces with signed version.

    # MIME / size enforcement
    if template.allowed_mime_types and data.content_type:
        ct = data.content_type
        ok = any(
            ct == allowed or (allowed.endswith("/*") and ct.startswith(allowed[:-1]))
            for allowed in template.allowed_mime_types
        )
        if not ok:
            raise HTTPException(status_code=400, detail=f"Unsupported file type. Allowed: {', '.join(template.allowed_mime_types)}")
    if template.max_size_mb and data.size and data.size > template.max_size_mb * 1024 * 1024:
        raise HTTPException(status_code=400, detail=f"File too large. Max {template.max_size_mb} MB.")

    try:
        doc = upload_document(
            db, ob, template,
            actor_id=current["id"],
            s3_key=data.s3_key, filename=data.filename,
            content_type=data.content_type, size=data.size,
            candidate_note=data.candidate_note, custom_fields=data.custom_fields,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    db.commit()
    db.refresh(doc)

    # Notify HR owner on candidate uploads
    if is_candidate and ob.hr_owner_id:
        notify(
            db, user_ids=[ob.hr_owner_id], actor_id=current["id"],
            kind="onboarding_doc_uploaded",
            title=f"New document: {template.name}",
            body=f"{person(current.get('name'))} · {data.filename}",
            entity_type="onboarding", entity_id=ob.id,
            email_context=_ob_ctx(db, ob, current, document=template.name),
        )
    return _doc_out(doc, template)


# ─── In-app signing (Phase 2) ─────────────────────────────────────────
# ─── HR fills per-candidate inputs for signable PDFs ─────────────────────
@router.get(
    "/{onboarding_id}/signing-inputs/{template_code}",
    response_model=SigningInputsOut,
)
def get_signing_inputs(
    onboarding_id: str, template_code: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Returns the form schema + suggested defaults + currently saved inputs
    for a signable doc. HR uses this to render the prepare-doc form; the
    candidate's signing modal also calls it to decide whether to render the
    'Waiting on HR' state."""
    from app.services.signing_templates import get_schema, compute_defaults, missing_required

    ob = db.query(Onboarding).filter(
        Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None),
    ).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if not _can_view(current, ob):
        raise HTTPException(status_code=403, detail="Forbidden")

    schema = get_schema(template_code)
    if schema is None:
        raise HTTPException(status_code=404, detail=f"No schema registered for '{template_code}'")

    saved = (ob.signing_doc_inputs or {}).get(template_code, {})
    return SigningInputsOut(
        template_code=template_code,
        schema_fields=schema["fields"],
        defaults=compute_defaults(template_code, ob),
        inputs=saved,
        ready_to_sign=not missing_required(template_code, saved),
        missing_required=missing_required(template_code, saved),
    )


@router.patch(
    "/{onboarding_id}/signing-inputs/{template_code}",
    response_model=SigningInputsOut,
)
def update_signing_inputs(
    onboarding_id: str, template_code: str, data: SigningInputsUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "edit")),
):
    """HR saves the per-candidate inputs for a signable doc. Validates against
    the template's schema (required + enum + integer bounds) and merges into
    `Onboarding.signing_doc_inputs[template_code]`. Audit step is recorded
    with a redacted diff (we don't dump CTC into the audit log)."""
    from app.services.signing_templates import (
        get_schema, validate_inputs, missing_required,
    )

    ob = db.query(Onboarding).filter(
        Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None),
    ).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")

    schema = get_schema(template_code)
    if schema is None:
        raise HTTPException(status_code=404, detail=f"No schema registered for '{template_code}'")

    errors = validate_inputs(template_code, data.inputs)
    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))

    # Merge — preserve any field HR didn't touch this round, in case the
    # frontend submits a partial payload.
    blob = dict(ob.signing_doc_inputs or {})
    existing = dict(blob.get(template_code, {}))
    existing.update(data.inputs)
    blob[template_code] = existing
    ob.signing_doc_inputs = blob
    flag_modified(ob, "signing_doc_inputs")

    log_step(
        db, ob.id, "edited", current["id"],
        note=f"Updated signing inputs for {template_code}",
        diff={"template_code": template_code, "fields_set": sorted(data.inputs.keys())},
    )
    db.commit()
    db.refresh(ob)

    saved = (ob.signing_doc_inputs or {}).get(template_code, {})
    return SigningInputsOut(
        template_code=template_code,
        schema_fields=schema["fields"],
        defaults={},  # not needed on save response — HR already has it
        inputs=saved,
        ready_to_sign=not missing_required(template_code, saved),
        missing_required=missing_required(template_code, saved),
    )


@router.patch(
    "/{onboarding_id}/candidate-signing-inputs/{template_code}",
    response_model=SignPrepareOut,
)
def candidate_update_signing_inputs(
    onboarding_id: str, template_code: str, data: SigningInputsUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Candidate fills in their own personal fields (e.g. BGV father's name,
    DOB, address). Only allows writing fields that are marked candidate_fillable
    in the template schema. Returns a SignPrepareOut so the frontend can
    immediately proceed to render the PDF if all required fields are now filled."""
    from app.services.signing_templates import (
        get_schema, missing_required, validate_inputs,
        candidate_fillable_fields, all_missing_are_candidate_fillable,
    )
    from app.services.onboarding_pdf import render_signable_pdf
    from app.services import s3 as s3svc
    import hashlib

    ob = db.query(Onboarding).filter(
        Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None),
    ).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if current["id"] != ob.candidate_user_id:
        raise HTTPException(status_code=403, detail="Only the candidate can fill their own fields")

    schema = get_schema(template_code)
    if schema is None:
        raise HTTPException(status_code=404, detail=f"No schema registered for '{template_code}'")

    cf = candidate_fillable_fields(template_code)
    disallowed = [k for k in data.inputs if k not in cf]
    if disallowed:
        raise HTTPException(status_code=403, detail=f"Fields not candidate-fillable: {', '.join(disallowed)}")

    errors = validate_inputs(template_code, {**((ob.signing_doc_inputs or {}).get(template_code, {})), **data.inputs})
    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))

    blob = dict(ob.signing_doc_inputs or {})
    existing = dict(blob.get(template_code, {}))
    existing.update(data.inputs)
    blob[template_code] = existing
    ob.signing_doc_inputs = blob
    flag_modified(ob, "signing_doc_inputs")
    db.commit()
    db.refresh(ob)

    inputs_blob = blob[template_code]
    missing = missing_required(template_code, inputs_blob)

    template_row = db.query(OnboardingDocTemplate).filter(
        OnboardingDocTemplate.code == template_code,
        OnboardingDocTemplate.active == True,  # noqa: E712
    ).first()
    if not template_row:
        raise HTTPException(status_code=404, detail="Template not found")

    if not missing:
        try:
            pdf_bytes = render_signable_pdf(
                template_code=template_code,
                candidate_name=_candidate_display_name(db, ob),
                inputs=inputs_blob,
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Could not generate document: {e}")
        s3_key = f"onboarding/{ob.id}/signables/{template_code}.pdf"
        s3svc.put_object_bytes(s3_key, pdf_bytes, content_type="application/pdf")
        return SignPrepareOut(
            template_id=template_row.id,
            template_name=template_row.name,
            template_code=template_code,
            ready_to_sign=True,
            unsigned_pdf_url=s3svc.presign_get(s3_key, f"{template_code}.pdf", expires=600, inline=True),
            unsigned_pdf_sha256=hashlib.sha256(pdf_bytes).hexdigest(),
        )

    return SignPrepareOut(
        template_id=template_row.id,
        template_name=template_row.name,
        template_code=template_code,
        ready_to_sign=False,
        missing_required=missing,
        candidate_fields=cf if all_missing_are_candidate_fillable(template_code, inputs_blob) else {},
        candidate_inputs=inputs_blob,
    )


def _candidate_display_name(db: Session, ob: Onboarding) -> str:
    """Resolve the candidate's display name for embedding in generated PDFs.
    Falls back to email local-part, then a generic placeholder."""
    cu = db.query(User).filter(User.id == ob.candidate_user_id).first()
    if cu and cu.name:
        return cu.name
    if cu and cu.email:
        return cu.email.split("@")[0]
    return "Candidate"


@router.post("/{onboarding_id}/sign/prepare", response_model=SignPrepareOut)
def sign_prepare(
    onboarding_id: str, data: SignPrepareRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Candidate hits this before drawing their signature.

    For templates with a registered Jinja schema (offer letter, NDA, MSA,
    BGV consent), we generate a per-candidate PDF from HR's saved inputs +
    the candidate's name and persist it to S3 at a stable key keyed by
    (onboarding, template). If HR hasn't filled the required fields yet, we
    short-circuit with `ready_to_sign=false` and a list of missing fields so
    the UI can render a "Waiting on HR" state.

    For legacy `inapp_signable` templates that still point at a static S3
    key via `signing_template_s3_key`, the old behaviour is preserved.
    """
    import hashlib
    from app.services import s3 as s3svc
    from app.services.signing_templates import (
        get_schema, missing_required, candidate_fillable_fields,
        all_missing_are_candidate_fillable,
    )
    from app.services.onboarding_pdf import render_signable_pdf

    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if current["id"] != ob.candidate_user_id and not current["is_admin"] and current["profile_name"] != "Manager":
        raise HTTPException(status_code=403, detail="Forbidden")

    template = db.query(OnboardingDocTemplate).filter(
        OnboardingDocTemplate.id == data.template_id,
        OnboardingDocTemplate.active == True,  # noqa: E712
    ).first()
    if not template:
        raise HTTPException(status_code=404, detail="Template not found or inactive")
    if not template.inapp_signable:
        raise HTTPException(status_code=400, detail="This template is not configured for in-app signing")
    schema = get_schema(template.code)
    inputs_blob = (ob.signing_doc_inputs or {}).get(template.code, {})

    # Path A — Jinja-backed templates: render per-candidate PDF on demand.
    if schema is not None:
        missing = missing_required(template.code, inputs_blob)
        if missing:
            cf = candidate_fillable_fields(template.code)
            can_self_fill = all_missing_are_candidate_fillable(template.code, inputs_blob)
            return SignPrepareOut(
                template_id=template.id,
                template_name=template.name,
                template_code=template.code,
                ready_to_sign=False,
                missing_required=missing,
                candidate_fields=cf if can_self_fill else {},
                candidate_inputs=inputs_blob,
            )

        try:
            pdf_bytes = render_signable_pdf(
                template_code=template.code,
                candidate_name=_candidate_display_name(db, ob),
                inputs=inputs_blob,
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Could not generate document: {e}")

        # Persist to a stable key so the signing service can re-fetch the
        # exact bytes the candidate saw when they hit submit. Overwrites on
        # each `prepare` call so HR edits to inputs always reflect.
        s3_key = f"onboarding/{ob.id}/signables/{template.code}.pdf"
        s3svc.put_object_bytes(s3_key, pdf_bytes, content_type="application/pdf")
        return SignPrepareOut(
            template_id=template.id,
            template_name=template.name,
            template_code=template.code,
            ready_to_sign=True,
            unsigned_pdf_url=s3svc.presign_get(s3_key, f"{template.code}.pdf", expires=600, inline=True),
            unsigned_pdf_sha256=hashlib.sha256(pdf_bytes).hexdigest(),
        )

    # Path B — legacy static template: keep old behaviour for any future
    # template that's flagged inapp_signable but doesn't have a Jinja schema.
    if not template.signing_template_s3_key:
        raise HTTPException(status_code=400, detail="This template is not configured for in-app signing")
    try:
        unsigned = s3svc.get_object_bytes(template.signing_template_s3_key)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not fetch template PDF: {e}")

    return SignPrepareOut(
        template_id=template.id,
        template_name=template.name,
        template_code=template.code,
        ready_to_sign=True,
        unsigned_pdf_url=s3svc.presign_get(
            template.signing_template_s3_key, f"{template.code}.pdf", expires=600, inline=True,
        ),
        unsigned_pdf_sha256=hashlib.sha256(unsigned).hexdigest(),
    )


@router.post("/{onboarding_id}/sign/submit", response_model=SignSubmitOut)
def sign_submit(
    onboarding_id: str, data: SignSubmitRequest,
    request: Request,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Candidate submits typed name + drawn signature PNG. Server stamps,
    hashes, and persists. MSA/NDA must come from the candidate's own session —
    HR cannot sign on their behalf even via this endpoint."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if current["id"] != ob.candidate_user_id:
        raise HTTPException(status_code=403, detail="Only the candidate can sign — HR cannot sign on their behalf")

    template = db.query(OnboardingDocTemplate).filter(
        OnboardingDocTemplate.id == data.template_id,
        OnboardingDocTemplate.active == True,  # noqa: E712
    ).first()
    if not template:
        raise HTTPException(status_code=404, detail="Template not found or inactive")

    from app.services.onboarding_signing import sign_document, _decode_png_data_url
    try:
        signature_png = _decode_png_data_url(data.signature_png_data_url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Capture audit metadata server-side; never trust client headers.
    fwd = request.headers.get("x-forwarded-for", "")
    signer_ip = (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else None))
    user_agent = request.headers.get("user-agent")

    try:
        signature, doc = sign_document(
            db, ob, template,
            signer_user_id=current["id"],
            typed_name=data.typed_name,
            signature_png=signature_png,
            signer_ip=signer_ip,
            user_agent=user_agent,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    db.refresh(signature)
    db.refresh(doc)

    # Notify HR owner that a signature landed.
    if ob.hr_owner_id:
        notify(
            db, user_ids=[ob.hr_owner_id], actor_id=current["id"],
            kind="onboarding_doc_uploaded",
            title=f"Signed: {template.name}",
            body=f"{person(current.get('name'))} signed as “{data.typed_name}”",
            entity_type="onboarding", entity_id=ob.id,
            email_context=_ob_ctx(db, ob, current, document=f"{template.name} (signed)"),
        )

    from app.services import s3 as s3svc
    return SignSubmitOut(
        signature_id=signature.id,
        document_id=doc.id,
        signed_pdf_url=s3svc.presign_get(doc.s3_key, doc.filename, expires=600),
    )


@router.get("/{onboarding_id}/signatures", response_model=List[OnboardingSignatureOut])
def list_signatures(
    onboarding_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """HR review queue: every signature event on this onboarding. Candidate
    can also see their own, but the raw signature PNG S3 key is HR-only."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if not _can_view(current, ob):
        raise HTTPException(status_code=403, detail="Forbidden")

    rows = db.query(OnboardingSignature).filter(
        OnboardingSignature.onboarding_id == onboarding_id,
    ).order_by(OnboardingSignature.signed_at).all()

    is_hr = current["is_admin"] or current["profile_name"] == "Manager"
    out: list[OnboardingSignatureOut] = []
    for s in rows:
        out.append(OnboardingSignatureOut(
            id=s.id, onboarding_id=s.onboarding_id, template_id=s.template_id,
            document_id=s.document_id, signer_user_id=s.signer_user_id,
            typed_name=s.typed_name,
            # Hide the raw signature PNG key from candidates — it's there for HR
            # to crop and verify against ID photos, not for the signer to re-fetch.
            signature_png_s3_key=s.signature_png_s3_key if is_hr else None,
            unsigned_pdf_sha256=s.unsigned_pdf_sha256,
            signed_pdf_sha256=s.signed_pdf_sha256,
            signed_pdf_s3_key=s.signed_pdf_s3_key,
            signer_ip=s.signer_ip if is_hr else None,
            user_agent=s.user_agent if is_hr else None,
            signed_at=s.signed_at,
        ))
    return out


# ─── Video KYC (Phase 3) ──────────────────────────────────────────────
def _kyc_out(k: KycVideo) -> KycVideoOut:
    return KycVideoOut(
        id=k.id, onboarding_id=k.onboarding_id, candidate_user_id=k.candidate_user_id,
        s3_key=k.s3_key, content_type=k.content_type, size=k.size, duration_ms=k.duration_ms,
        snapshot_s3_key=k.snapshot_s3_key,
        capture_ip=k.capture_ip, user_agent=k.user_agent, captured_at=k.captured_at,
        status=k.status, reviewer_id=k.reviewer_id, review_note=k.review_note,
        reviewed_at=k.reviewed_at, current=k.current,
    )


@router.post("/{onboarding_id}/kyc/presign", response_model=KycPresignOut)
def kyc_presign(
    onboarding_id: str, data: KycPresignRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Candidate hits this right before recording. Server picks the S3 key
    and returns a presigned PUT — the client uploads the WebM blob directly
    to S3, then calls /submit to register the row."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if current["id"] != ob.candidate_user_id:
        raise HTTPException(status_code=403, detail="Only the candidate can record KYC")

    from app.services.onboarding_kyc import make_upload_key
    from app.services import s3 as s3svc
    s3_key = make_upload_key(onboarding_id, data.content_type)
    pre = s3svc.presign_put(s3_key, data.content_type)
    return KycPresignOut(upload_url=pre["upload_url"], s3_key=s3_key, headers=pre["headers"])


@router.post("/{onboarding_id}/kyc/submit", response_model=KycVideoOut)
def kyc_submit(
    onboarding_id: str, data: KycSubmitRequest,
    request: Request,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Register the just-uploaded recording. Captures IP + UA server-side."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if current["id"] != ob.candidate_user_id:
        raise HTTPException(status_code=403, detail="Only the candidate can submit KYC")

    fwd = request.headers.get("x-forwarded-for", "")
    capture_ip = (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else None))
    user_agent = request.headers.get("user-agent")

    from app.services.onboarding_kyc import register_submission
    try:
        row = register_submission(
            db, ob,
            candidate_user_id=current["id"],
            s3_key=data.s3_key,
            content_type=data.content_type,
            size=data.size,
            duration_ms=data.duration_ms,
            snapshot_png_data_url=data.snapshot_png_data_url,
            capture_ip=capture_ip,
            user_agent=user_agent,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    db.refresh(row)

    if ob.hr_owner_id:
        notify(
            db, user_ids=[ob.hr_owner_id], actor_id=current["id"],
            kind="onboarding_doc_uploaded",
            title="KYC video submitted",
            body=f"{person(current.get('name'))} · ready for review",
            entity_type="onboarding", entity_id=ob.id,
            email_context=_ob_ctx(db, ob, current, document="KYC video"),
        )
    return _kyc_out(row)


@router.get("/{onboarding_id}/kyc/me", response_model=KycStatusOut)
def kyc_my_status(
    onboarding_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Candidate dashboard probes this to render 'Start KYC' / 'KYC under review'
    / 'KYC approved' / 'KYC rejected — re-record'."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if not _can_view(current, ob):
        raise HTTPException(status_code=403, detail="Forbidden")

    # Look at the latest row regardless of `current` so the candidate sees the
    # rejection note from their last attempt even after we flip current=false.
    row = (
        db.query(KycVideo)
        .filter(KycVideo.onboarding_id == onboarding_id)
        .order_by(KycVideo.captured_at.desc())
        .first()
    )
    if not row:
        return KycStatusOut(has_submission=False)
    return KycStatusOut(
        has_submission=True,
        status=row.status,
        review_note=row.review_note,
        captured_at=row.captured_at,
    )


@router.get("/{onboarding_id}/kyc", response_model=List[KycVideoOut])
def kyc_list(
    onboarding_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("onboarding", "view")),
):
    """HR-only history of every KYC submission on this onboarding."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    rows = (
        db.query(KycVideo)
        .filter(KycVideo.onboarding_id == onboarding_id)
        .order_by(KycVideo.captured_at.desc())
        .all()
    )
    return [_kyc_out(r) for r in rows]


@router.post("/kyc/{kyc_id}/review", response_model=KycVideoOut)
def kyc_review(
    kyc_id: str, data: KycReviewRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "edit")),
):
    row = db.query(KycVideo).filter(KycVideo.id == kyc_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="KYC video not found")

    from app.services.onboarding_kyc import review as kyc_review_action
    try:
        row = kyc_review_action(db, row, actor_id=current["id"], action=data.action, note=data.note)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    db.refresh(row)

    if row.status in ("rejected", "resubmit_requested"):
        notify(
            db, user_ids=[row.candidate_user_id], actor_id=current["id"],
            kind="onboarding_doc_review",
            title="Action needed: KYC video",
            body=data.note or "Please record and submit it again.",
            entity_type="onboarding", entity_id=row.onboarding_id,
            email_context={"employee_name": "", "actor_name": person(current.get("name")), "status": "",
                           "document": "KYC video", "note": data.note or ""},
        )
    return _kyc_out(row)


@router.get("/kyc/{kyc_id}/download")
def kyc_download(
    kyc_id: str,
    kind: str = "video",  # video | snapshot
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """HR-only signed download. Never exposed to candidates — the recording
    is for internal verification."""
    row = db.query(KycVideo).filter(KycVideo.id == kyc_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="KYC video not found")
    is_hr = current["is_admin"] or current["profile_name"] == "Manager"
    if not is_hr:
        raise HTTPException(status_code=403, detail="Forbidden")

    if kind == "snapshot":
        if not row.snapshot_s3_key:
            raise HTTPException(status_code=404, detail="No snapshot stored")
        key = row.snapshot_s3_key
        filename = f"kyc_{row.id}.png"
    else:
        key = row.s3_key
        ext = key.rsplit(".", 1)[-1] if "." in key else "webm"
        filename = f"kyc_{row.id}.{ext}"
    from app.services import s3 as s3svc
    return {"url": s3svc.presign_get(key, filename, expires=600)}


# ─── Face match (Phase 4) ─────────────────────────────────────────────
def _face_match_out(r: FaceMatchResult) -> FaceMatchResultOut:
    return FaceMatchResultOut(
        id=r.id, onboarding_id=r.onboarding_id, kyc_video_id=r.kyc_video_id,
        aadhaar_doc_id=r.aadhaar_doc_id, pan_doc_id=r.pan_doc_id,
        kyc_snapshot_s3_key=r.kyc_snapshot_s3_key,
        provider=r.provider, model=r.model,
        similarity_pct=r.similarity_pct, threshold_used=r.threshold_used,
        decision=r.decision, rationale=r.rationale, error=r.error,
        requested_by_id=r.requested_by_id, duration_ms=r.duration_ms,
        hr_override=r.hr_override, hr_note=r.hr_note,
        reviewer_id=r.reviewer_id, reviewed_at=r.reviewed_at,
        current=r.current, created_at=r.created_at,
    )


@router.post("/{onboarding_id}/face-match/run", response_model=FaceMatchResultOut)
def face_match_run(
    onboarding_id: str, data: FaceMatchRunRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "edit")),
):
    """HR triggers a Gemini face-match run. Advisory only — HR records a
    separate override on the resulting row before the onboarding can be
    completed. Idempotent in spirit: re-running marks the previous row as
    non-current and creates a fresh one (history is preserved)."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")

    from app.services.onboarding_face_match import run_face_match
    row = run_face_match(
        db, ob,
        requested_by_id=current["id"],
        aadhaar_template_code=data.aadhaar_template_code,
        pan_template_code=data.pan_template_code,
        threshold_pct=data.threshold_pct,
    )
    log_step(
        db, ob.id, "edited", current["id"],
        note=f"Face-match run: {row.decision}"
             + (f" ({int(row.similarity_pct)}% similarity)" if row.similarity_pct is not None else ""),
        diff={"face_match_id": row.id, "decision": row.decision,
              "similarity_pct": row.similarity_pct},
    )
    db.commit()
    db.refresh(row)
    return _face_match_out(row)


@router.get("/{onboarding_id}/face-match", response_model=List[FaceMatchResultOut])
def face_match_list(
    onboarding_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("onboarding", "view")),
):
    """HR-only history of every face-match run on this onboarding."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    rows = (
        db.query(FaceMatchResult)
        .filter(FaceMatchResult.onboarding_id == onboarding_id)
        .order_by(FaceMatchResult.created_at.desc())
        .all()
    )
    return [_face_match_out(r) for r in rows]


@router.get("/{onboarding_id}/face-match/latest", response_model=Optional[FaceMatchResultOut])
def face_match_latest(
    onboarding_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("onboarding", "view")),
):
    """Convenience for the HR detail page — return only the current row."""
    ob = db.query(Onboarding).filter(Onboarding.id == onboarding_id, Onboarding.deleted_at.is_(None)).first()
    if not ob:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    row = (
        db.query(FaceMatchResult)
        .filter(
            FaceMatchResult.onboarding_id == onboarding_id,
            FaceMatchResult.current == True,  # noqa: E712
        )
        .order_by(FaceMatchResult.created_at.desc())
        .first()
    )
    return _face_match_out(row) if row else None


@router.post("/face-match/{result_id}/override", response_model=FaceMatchResultOut)
def face_match_override(
    result_id: str, data: FaceMatchOverrideRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "edit")),
):
    """HR records their final call on a face-match row. The model's `decision`
    stays untouched — `hr_override` lives alongside as the authoritative
    answer for the completion check."""
    row = db.query(FaceMatchResult).filter(FaceMatchResult.id == result_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Face-match result not found")

    from app.services.onboarding_face_match import apply_hr_override
    try:
        row = apply_hr_override(
            db, row,
            reviewer_id=current["id"],
            hr_override=data.hr_override,
            hr_note=data.hr_note,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    log_step(
        db, row.onboarding_id, "edited", current["id"],
        note=f"Face-match override: {data.hr_override or 'cleared'}",
        diff={"face_match_id": row.id, "hr_override": data.hr_override},
    )
    db.commit()
    db.refresh(row)
    return _face_match_out(row)


@router.post("/documents/{document_id}/review", response_model=DocumentOut)
def review_doc(
    document_id: str, data: DocumentReview,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "edit")),
):
    doc = db.query(OnboardingDocument).filter(OnboardingDocument.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    template = db.query(OnboardingDocTemplate).filter(OnboardingDocTemplate.id == doc.template_id).first()
    try:
        doc = review_document(db, doc, actor_id=current["id"], action=data.action, note=data.note)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # If this was the last pending doc, recompute onboarding status
    ob = db.query(Onboarding).filter(Onboarding.id == doc.onboarding_id).first()
    if ob:
        maybe_advance_after_doc_change(db, ob, current["id"])
        # Notify candidate on rejection / resubmit
        if doc.status in ("rejected", "resubmit_requested"):
            doc_name = template.name if template else "a document"
            notify(
                db, user_ids=[ob.candidate_user_id], actor_id=current["id"],
                kind="onboarding_doc_review",
                title=f"Action needed: {doc_name}",
                body=data.note or "Please upload it again.",
                entity_type="onboarding", entity_id=ob.id,
                email_context=_ob_ctx(db, ob, current, document=doc_name, note=data.note),
            )

    db.commit()
    db.refresh(doc)
    return _doc_out(doc, template)


@router.get("/documents/{document_id}/download")
def doc_presigned_get(
    document_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Presigned-GET for an already-uploaded document.
    Candidates can download their own; HR/admin can download any."""
    doc = db.query(OnboardingDocument).filter(OnboardingDocument.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    ob = db.query(Onboarding).filter(Onboarding.id == doc.onboarding_id).first()
    if not ob or not _can_view(current, ob):
        raise HTTPException(status_code=403, detail="Forbidden")
    from app.services import s3 as s3svc
    url = s3svc.presign_get(doc.s3_key, doc.filename)
    return {"url": url}


@router.delete("/documents/{document_id}", response_model=DocumentOut)
def remove_document(
    document_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Soft-remove a single multi-file upload.

    Constraints:
      • Only allowed on multi-file templates. Single-file slots supersede on
        re-upload — there's nothing to remove individually.
      • Caller must be the original uploader OR an HR/admin reviewer.
      • Cannot remove an approved row — those are evidence and stay.
      • Onboarding must be non-terminal (no edits after completion / reject /
        withdrawal).

    Effect: flips `current=false` and `status="superseded"`. The S3 object
    stays so HR can still inspect what was removed. Audit log captures the
    action.
    """
    doc = db.query(OnboardingDocument).filter(OnboardingDocument.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    ob = db.query(Onboarding).filter(Onboarding.id == doc.onboarding_id).first()
    if not ob or ob.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Onboarding not found")
    if ob.status in ("completed", "rejected", "withdrawn"):
        raise HTTPException(status_code=400, detail=f"Cannot edit a {ob.status} onboarding")

    is_hr = current["is_admin"] or current["profile_name"] == "Manager"
    is_uploader = doc.uploaded_by_id == current["id"]
    if not (is_hr or is_uploader):
        raise HTTPException(status_code=403, detail="Forbidden")

    template = (
        db.query(OnboardingDocTemplate)
        .filter(OnboardingDocTemplate.id == doc.template_id)
        .first()
    )
    if not template or not template.multi_file:
        raise HTTPException(
            status_code=400,
            detail="This document slot doesn't allow per-file removal. Re-upload to replace it instead.",
        )

    if not doc.current:
        raise HTTPException(status_code=400, detail="Document is already superseded")
    if doc.status == "approved":
        raise HTTPException(
            status_code=400,
            detail="Approved documents can't be removed. Ask HR to reject first if it needs to come out.",
        )

    doc.current = False
    doc.status = "superseded"
    log_step(
        db, ob.id, "edited", current["id"],
        note=f"Removed document: {doc.filename}",
        diff={"removed_document_id": doc.id, "template_id": doc.template_id},
    )
    db.commit()
    db.refresh(doc)
    return _doc_out(doc, template)


# (`/me` + `/reports/*` were moved up — see above the `/{onboarding_id}` route.)
