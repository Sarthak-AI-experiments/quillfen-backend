"""Onboarding state machine, doc review, BGV transitions, audit.

Every mutation goes through this module so the audit trail in `onboarding_steps`
remains the sole source of truth about what changed.
"""
from datetime import date, datetime, timezone, timedelta
from typing import Optional, Dict, Any
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified
import secrets

from app.config import get_settings
from app.models.onboarding import (
    Onboarding, OnboardingDocTemplate, OnboardingDocument, OnboardingStep,
    CandidateInviteToken,
)


# 7 days, from the shared external-token policy (Satish, 2026-08-28) — every
# credential handed outside the org expires on the same clock.
INVITE_TTL_DAYS = get_settings().external_token_ttl_days


def log_step(
    db: Session,
    onboarding_id: str,
    step: str,
    actor_id: Optional[str],
    note: Optional[str] = None,
    diff: Optional[Dict[str, Any]] = None,
    snapshot: Optional[Dict[str, Any]] = None,
) -> None:
    db.add(OnboardingStep(
        onboarding_id=onboarding_id,
        step=step,
        actor_id=actor_id,
        note=note,
        diff=diff or {},
        snapshot=snapshot,
    ))
    # caller is responsible for commit


def make_invite_token(db: Session, candidate_user_id: str, onboarding_id: str) -> CandidateInviteToken:
    token_str = secrets.token_urlsafe(32)
    tok = CandidateInviteToken(
        candidate_user_id=candidate_user_id,
        onboarding_id=onboarding_id,
        token=token_str,
        expires_at=datetime.now(timezone.utc) + timedelta(days=INVITE_TTL_DAYS),
    )
    db.add(tok)
    return tok


def consume_invite_token(db: Session, token_str: str) -> CandidateInviteToken:
    tok = db.query(CandidateInviteToken).filter(CandidateInviteToken.token == token_str).first()
    if not tok:
        raise ValueError("Invalid invite token")
    if tok.consumed_at is not None:
        raise ValueError("Invite has already been used")
    if tok.expires_at < datetime.now(timezone.utc):
        raise ValueError("Invite has expired — ask HR for a new link")
    tok.consumed_at = datetime.now(timezone.utc)
    return tok


# ─── State machine helpers ──────────────────────────────────────────────
TERMINAL_STATES = {"completed", "rejected", "withdrawn"}


def transition_status(
    db: Session, ob: Onboarding, new_status: str, actor_id: Optional[str], note: Optional[str] = None,
) -> None:
    if ob.status == new_status:
        return
    if ob.status in TERMINAL_STATES:
        raise ValueError(f"Onboarding is already {ob.status} and cannot transition")
    diff = {"status": {"before": ob.status, "after": new_status}}
    ob.status = new_status
    now = datetime.now(timezone.utc)
    if new_status == "started" and not ob.started_at:
        ob.started_at = now
    if new_status == "docs_submitted" and not ob.docs_submitted_at:
        ob.docs_submitted_at = now
    if new_status == "completed" and not ob.completed_at:
        ob.completed_at = now
    log_step(db, ob.id, new_status, actor_id, note=note, diff=diff)


def maybe_advance_after_doc_change(db: Session, ob: Onboarding, actor_id: Optional[str]) -> None:
    """After any document upload/review, recompute and bump status if appropriate.

    invited        → started: when the candidate uploads their first doc.
    started        → docs_in_progress: same trigger; lumps with above.
    docs_in_progress → docs_submitted: when every required candidate-uploaded
                                       template has a non-rejected current doc.
    """
    if ob.status in TERMINAL_STATES:
        return

    docs = (
        db.query(OnboardingDocument)
        .filter(
            OnboardingDocument.onboarding_id == ob.id,
            OnboardingDocument.current == True,  # noqa: E712
        )
        .all()
    )
    by_template = {d.template_id: d for d in docs}

    if ob.status in ("invited", "started"):
        if any(d.uploaded_by_id == ob.candidate_user_id for d in docs):
            transition_status(db, ob, "docs_in_progress", actor_id)

    if ob.status in ("docs_in_progress",):
        required_templates = (
            db.query(OnboardingDocTemplate)
            .filter(
                OnboardingDocTemplate.required == True,  # noqa: E712
                OnboardingDocTemplate.active == True,    # noqa: E712
                OnboardingDocTemplate.hr_uploaded == False,  # noqa: E712
                OnboardingDocTemplate.kind == ob.kind,
            )
            .all()
        )
        all_in = True
        for t in required_templates:
            d = by_template.get(t.id)
            if not d or d.status in ("rejected", "resubmit_requested"):
                all_in = False
                break
        if all_in and required_templates:
            transition_status(db, ob, "docs_submitted", actor_id)


def upload_document(
    db: Session,
    ob: Onboarding,
    template: OnboardingDocTemplate,
    *,
    actor_id: str,
    s3_key: str,
    filename: str,
    content_type: Optional[str],
    size: Optional[int],
    candidate_note: Optional[str],
    custom_fields: Optional[Dict[str, Any]],
) -> OnboardingDocument:
    if ob.status in TERMINAL_STATES:
        raise ValueError(f"Cannot upload — onboarding is {ob.status}")

    # Mark previous current row as superseded (versioning)
    prev = (
        db.query(OnboardingDocument)
        .filter(
            OnboardingDocument.onboarding_id == ob.id,
            OnboardingDocument.template_id == template.id,
            OnboardingDocument.current == True,  # noqa: E712
        )
        .first()
    )
    version = 1
    if prev and not template.multi_file:
        prev.current = False
        if prev.status not in ("approved",):
            prev.status = "superseded"
        version = (prev.version or 1) + 1

    doc = OnboardingDocument(
        onboarding_id=ob.id,
        template_id=template.id,
        version=version,
        current=True,
        s3_key=s3_key,
        filename=filename,
        content_type=content_type,
        size=size,
        uploaded_by_id=actor_id,
        candidate_note=candidate_note,
        custom_fields=custom_fields or {},
        status="pending_review",
    )
    db.add(doc)
    db.flush()

    log_step(
        db, ob.id, "doc_uploaded", actor_id,
        diff={"template_id": template.id, "version": version, "filename": filename},
    )
    maybe_advance_after_doc_change(db, ob, actor_id)
    return doc


def review_document(
    db: Session, doc: OnboardingDocument, *, actor_id: str, action: str, note: Optional[str],
) -> OnboardingDocument:
    if doc.status not in ("pending_review",):
        raise ValueError(f"Document is {doc.status} and cannot be reviewed")
    doc.reviewer_id = actor_id
    doc.review_note = note
    doc.reviewed_at = datetime.now(timezone.utc)
    if action == "approve":
        doc.status = "approved"
        step = "doc_approved"
    elif action == "reject":
        doc.status = "rejected"
        step = "doc_rejected"
    elif action == "request_resubmit":
        doc.status = "resubmit_requested"
        step = "resubmit_requested"
    else:
        raise ValueError(f"Unknown action: {action}")
    log_step(db, doc.onboarding_id, step, actor_id, note=note,
             diff={"document_id": doc.id, "template_id": doc.template_id, "action": action})
    return doc


def update_bgv(db: Session, ob: Onboarding, *, actor_id: str, new_status: str, note: Optional[str]) -> None:
    if ob.bgv_status == new_status:
        return
    diff = {"bgv_status": {"before": ob.bgv_status, "after": new_status}}
    ob.bgv_status = new_status
    log_step(db, ob.id, "bgv_status_changed", actor_id, note=note, diff=diff)

    # Mirror onto onboarding state where applicable
    if new_status in ("initiated", "in_progress") and ob.status in (
        "docs_submitted", "started", "docs_in_progress",
    ):
        transition_status(db, ob, "bgv_in_progress", actor_id)
    if new_status in ("cleared", "discrepancy", "failed") and ob.status == "bgv_in_progress":
        transition_status(db, ob, "bgv_completed", actor_id)


def check_completion_preconditions(db: Session, ob: Onboarding) -> list[str]:
    """Return a list of human-readable reasons completion should NOT proceed.

    Empty list = good to go. Used as a soft guardrail by `decide_onboarding`
    and surfaced as a 400 unless the caller passes `force=True`. Offboarding
    rows are exempt — these checks only apply to hiring onboardings.
    """
    if ob.kind != "onboarding":
        return []

    # Local imports avoid pulling KYC/face-match models into this module's
    # import graph (resume worker boots this service too).
    from app.models.onboarding import KycVideo, FaceMatchResult

    problems: list[str] = []

    # KYC must be approved — pending_review / rejected / no submission all block.
    kyc = (
        db.query(KycVideo)
        .filter(KycVideo.onboarding_id == ob.id)
        .order_by(KycVideo.captured_at.desc())
        .first()
    )
    if not kyc:
        problems.append("Candidate hasn't submitted their video KYC yet.")
    elif kyc.status != "approved":
        problems.append(
            f"Video KYC is '{kyc.status.replace('_', ' ')}' — approve it before completing."
        )

    # Face-match must exist AND have an explicit HR override. The model's
    # `decision` alone is advisory and never sufficient on its own.
    fm = (
        db.query(FaceMatchResult)
        .filter(
            FaceMatchResult.onboarding_id == ob.id,
            FaceMatchResult.current == True,  # noqa: E712
        )
        .order_by(FaceMatchResult.created_at.desc())
        .first()
    )
    if not fm:
        problems.append("No face-match run yet — run it from the identity verification panel.")
    elif fm.hr_override is None:
        problems.append(
            f"Face-match decision is '{fm.decision}' but HR hasn't recorded a final override yet."
        )
    elif fm.hr_override == "mismatch":
        problems.append("Face-match is marked as MISMATCH by HR.")

    return problems


def decide_onboarding(
    db: Session, ob: Onboarding, *, actor_id: str, action: str, note: Optional[str],
    force: bool = False,
) -> None:
    from app.models.user import User
    from app.models.permission import Profile

    cand_pid = db.query(Profile.id).filter(
        Profile.name == "Candidate", Profile.is_system.is_(True),
    ).scalar()
    member_pid = db.query(Profile.id).filter(
        Profile.name == "Member", Profile.is_system.is_(True),
    ).scalar()

    if action == "complete":
        if ob.status in TERMINAL_STATES:
            raise ValueError(f"Already {ob.status}")
        # Soft guardrail: refuse to promote a candidate to member unless KYC
        # is approved and HR has recorded a face-match override. `force=True`
        # lets HR proceed anyway — the bypass is audited.
        problems = check_completion_preconditions(db, ob)
        if problems and not force:
            raise ValueError(
                "Cannot complete onboarding:\n• " + "\n• ".join(problems)
                + "\nFix these or pass force=true to override."
            )
        if problems and force:
            # Dedicated step name so a future audit query can find every
            # forced completion without sifting through generic `edited` rows.
            log_step(
                db, ob.id, "completion_bypass", actor_id,
                note="Completion preconditions bypassed via force=true",
                diff={"bypassed_preconditions": problems},
            )
        transition_status(db, ob, "completed", actor_id, note=note)
        u = db.query(User).filter(User.id == ob.candidate_user_id).first()
        if u and ob.kind == "offboarding":
            # Offboarding complete → deactivate the user, set exit_date to LWD or today.
            u.active = False
            if not u.exit_date:
                u.exit_date = ob.last_working_day or datetime.now(timezone.utc).date()
            log_step(db, ob.id, "edited", actor_id,
                     note="Employee deactivated on offboarding completion",
                     diff={"user_active": {"before": True, "after": False},
                           "user_exit_date": {"after": u.exit_date.isoformat() if u.exit_date else None}})
        elif u and cand_pid and u.profile_id == cand_pid:
            # Onboarding complete → promote candidate to member.
            u.profile_id = member_pid
            if not u.hire_date:
                u.hire_date = ob.start_date or datetime.now(timezone.utc).date()
            log_step(db, ob.id, "edited", actor_id,
                     note="Candidate promoted to member on completion",
                     diff={"user_profile": {"before": "Candidate", "after": "Member"}})
    elif action == "reject":
        if ob.status in TERMINAL_STATES:
            raise ValueError(f"Already {ob.status}")
        transition_status(db, ob, "rejected", actor_id, note=note)
        # Deactivate the candidate user so they can't sign in further
        u = db.query(User).filter(User.id == ob.candidate_user_id).first()
        if u and cand_pid and u.profile_id == cand_pid:
            u.active = False
    elif action == "withdraw":
        if ob.status in TERMINAL_STATES:
            raise ValueError(f"Already {ob.status}")
        transition_status(db, ob, "withdrawn", actor_id, note=note)
        u = db.query(User).filter(User.id == ob.candidate_user_id).first()
        if u and cand_pid and u.profile_id == cand_pid:
            u.active = False
    elif action == "reopen":
        if ob.status not in TERMINAL_STATES:
            raise ValueError("Only terminal onboardings can be reopened")
        snapshot = {"status": ob.status, "completed_at": ob.completed_at.isoformat() if ob.completed_at else None}
        ob.status = "hr_review"
        ob.completed_at = None
        # If they had been promoted on completion, do NOT demote — they're already
        # a real employee. Only re-activate if rejected/withdrawn revoked access.
        u = db.query(User).filter(User.id == ob.candidate_user_id).first()
        if u and not u.active:
            u.active = True
        log_step(db, ob.id, "reopened", actor_id, note=note, snapshot=snapshot)
    else:
        raise ValueError(f"Unknown action: {action}")
