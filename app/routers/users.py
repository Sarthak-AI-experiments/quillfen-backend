import logging
from html import escape as _esc
import secrets
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models.user import User, UserInviteToken
from app.models.permission import Profile
from app.auth.password import hash_password
from app.auth.jwt import require_admin, get_current_user, require_non_candidate
from app.auth.permissions import is_admin_profile
from app.schemas.user import (
    UserCreate, UserUpdate, UserResetPassword, UserOut,
    UserInviteVerifyOut, UserInviteAccept,
)


def _candidate_profile_id(db: Session) -> Optional[str]:
    p = db.query(Profile).filter(Profile.name == "Candidate", Profile.is_system.is_(True)).first()
    return p.id if p else None


def _admin_profile_id(db: Session) -> Optional[str]:
    p = db.query(Profile).filter(Profile.name == "Administrator", Profile.is_system.is_(True)).first()
    return p.id if p else None


def _validate_profile(db: Session, profile_id: Optional[str]) -> Optional[str]:
    if not profile_id:
        return None
    p = db.query(Profile).filter(Profile.id == profile_id).first()
    if not p:
        raise HTTPException(status_code=400, detail="Profile not found")
    return profile_id


def _sync_bd_team(db, user_id: str, profile_id: str | None) -> None:
    """HR assigns a leads-granting profile -> the person gets their tab on the
    living sheet automatically (Satish, 2026-09-01). One direction only:
    removing someone from the lead team is a deliberate act on Lead Settings,
    never a side effect of a profile tweak."""
    if not profile_id:
        return
    from app.models.bd_lead import BdTeamMember
    from app.models.permission import ProfilePermission
    grants = db.query(ProfilePermission).filter(
        ProfilePermission.profile_id == profile_id,
        ProfilePermission.module == "leads",
        ProfilePermission.action == "view",
        ProfilePermission.scope != "none",
    ).first()
    if grants and not db.query(BdTeamMember).filter(BdTeamMember.user_id == user_id).first():
        db.add(BdTeamMember(user_id=user_id))


router = APIRouter(prefix="/users", tags=["Users"])
log = logging.getLogger(__name__)
settings = get_settings()

INVITE_TTL_DAYS = get_settings().external_token_ttl_days  # shared external-token policy


@router.get("", response_model=List[UserOut])
def list_users(
    include_candidates: bool = False,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    # The directory is widely used for assignee/owner pickers, so we don't gate
    # by admin. But non-admins must not see HR-sensitive fields (hire/exit
    # dates, gender, probation, manager links) — those leak the org chart.
    q = db.query(User)
    if not include_candidates:
        cand_id = _candidate_profile_id(db)
        if cand_id:
            q = q.filter((User.profile_id != cand_id) | (User.profile_id.is_(None)))
    rows = q.order_by(User.created_at.desc()).all()
    redact = not is_admin_profile(db, current["id"])
    return [UserOut.model_validate(_to_out(r, redact_sensitive=redact)) for r in rows]


@router.post("", response_model=UserOut)
def create_user(
    data: UserCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    email = data.email.lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=400, detail="Email already in use")
    if not data.send_invite and not data.password:
        raise HTTPException(
            status_code=400,
            detail="Either send_invite must be true or a password must be provided.",
        )
    manager_id = _validate_manager(db, data.manager_id, exclude_self_id=None)
    secondary_manager_id = _validate_manager(db, data.secondary_manager_id, exclude_self_id=None)
    if manager_id and secondary_manager_id and manager_id == secondary_manager_id:
        raise HTTPException(status_code=400, detail="Primary and secondary manager must be different")
    profile_id = _validate_profile(db, data.profile_id)

    # If we're sending an invite, the user picks their own password later.
    # We still need a non-null password_hash so logins can never go through
    # without a deliberate password set. Use a random unguessable one.
    raw_password = data.password or secrets.token_urlsafe(32)

    user = User(
        email=email,
        name=data.name,
        password_hash=hash_password(raw_password),
        profile_id=profile_id,
        manager_id=manager_id,
        secondary_manager_id=secondary_manager_id,
        gender=data.gender,
        hire_date=data.hire_date,
        exit_date=data.exit_date,
        probation_days=data.probation_days,
    )
    db.add(user)
    db.flush()
    _sync_bd_team(db, user.id, user.profile_id)

    if data.send_invite:
        token_str = secrets.token_urlsafe(32)
        tok = UserInviteToken(
            user_id=user.id,
            token=token_str,
            expires_at=datetime.now(timezone.utc) + timedelta(days=INVITE_TTL_DAYS),
            created_by_id=current["id"],
        )
        db.add(tok)
        db.commit()
        db.refresh(user)

        # Queued via the email outbox — delivered (with retry) by the drain.
        # If queueing fails, the user record still exists; admin can retry
        # via POST /users/{id}/resend-invite.
        invite_link = f"{settings.frontend_url}/invite/accept?token={token_str}"
        try:
            from app.services.email_outbox import queue_email
            from app.services.invite_emails import build_invite_email
            subject, html, text = build_invite_email(
                kind="user_invite", name=data.name, invite_link=invite_link,
                expires_days=INVITE_TTL_DAYS,
                inviter_name=current.get("name"), inviter_email=current.get("email"),
            )
            queue_email(
                db, kind="user_invite", to_email=email,
                subject=subject, html=html, text=text,
                user_id=user.id,
                reply_to=current.get("email"),
            )
            db.commit()
        except Exception as e:
            log.warning("Invite email queue failed for %s: %s", email, e)
            # Don't fail the user creation. Admin can use resend.
        return UserOut.model_validate(_to_out(user))

    db.commit()
    db.refresh(user)
    return UserOut.model_validate(_to_out(user))


@router.post("/{user_id}/resend-invite")
def resend_invite(
    user_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    """Generate a fresh invite token + email for an existing user.
    Useful when the original invite expired, was lost, or never delivered."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Invalidate any unused tokens so old links can't be used.
    pending = (
        db.query(UserInviteToken)
        .filter(
            UserInviteToken.user_id == user.id,
            UserInviteToken.consumed_at.is_(None),
        ).all()
    )
    now = datetime.now(timezone.utc)
    for t in pending:
        t.expires_at = now

    token_str = secrets.token_urlsafe(32)
    tok = UserInviteToken(
        user_id=user.id,
        token=token_str,
        expires_at=now + timedelta(days=INVITE_TTL_DAYS),
        created_by_id=current["id"],
    )
    db.add(tok)
    db.commit()

    invite_link = f"{settings.frontend_url}/invite/accept?token={token_str}"
    try:
        from app.services.email_outbox import queue_email
        from app.services.invite_emails import build_invite_email
        subject, html, text = build_invite_email(
            kind="user_invite", name=user.name, invite_link=invite_link,
            expires_days=INVITE_TTL_DAYS, resent=True,
            inviter_name=current.get("name"), inviter_email=current.get("email"),
        )
        queue_email(
            db, kind="user_invite", to_email=user.email,
            subject=subject, html=html, text=text,
            user_id=user.id,
            reply_to=current.get("email"),
        )
        db.commit()
    except Exception as e:
        log.warning("Invite resend queue failed for %s: %s", user.email, e)
        raise HTTPException(status_code=502, detail=f"Email queue failed: {e}")
    return {"ok": True}


@router.get("/{user_id}", response_model=UserOut)
def get_user(
    user_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    # Non-admins viewing someone else only get the picker-safe view.
    redact = not is_admin_profile(db, current["id"]) and user.id != current["id"]
    return UserOut.model_validate(_to_out(user, redact_sensitive=redact))


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: str,
    data: UserUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    is_self = user.id == current["id"]
    admin_pid = _admin_profile_id(db)
    # Block self-demote / self-deactivate when this would leave zero active admins.
    if (
        is_self
        and admin_pid
        and "profile_id" in data.model_fields_set
        and data.profile_id != admin_pid
    ):
        active_admins = db.query(User).filter(
            User.profile_id == admin_pid, User.active.is_(True)
        ).count()
        if active_admins <= 1:
            raise HTTPException(status_code=400, detail="Cannot demote the only active admin")
    if is_self and data.active is False:
        raise HTTPException(status_code=400, detail="Cannot deactivate yourself")

    if data.name is not None:
        user.name = data.name
    if "profile_id" in data.model_fields_set:
        # empty string clears, real id assigns
        user.profile_id = _validate_profile(db, data.profile_id or None)
        _sync_bd_team(db, user.id, user.profile_id)
    if data.active is not None:
        user.active = data.active
    if data.attendance_tracked is not None:
        user.attendance_tracked = data.attendance_tracked
    if data.manager_id is not None:
        # empty string clears the manager
        user.manager_id = _validate_manager(db, data.manager_id or None, exclude_self_id=user.id)
    if data.secondary_manager_id is not None:
        user.secondary_manager_id = _validate_manager(db, data.secondary_manager_id or None, exclude_self_id=user.id)
    if user.manager_id and user.secondary_manager_id and user.manager_id == user.secondary_manager_id:
        raise HTTPException(status_code=400, detail="Primary and secondary manager must be different")
    if data.gender is not None:
        user.gender = data.gender
    fields_set = data.model_fields_set
    # For these nullable date / int fields, explicit None means "clear it" — distinguish
    # from "field omitted" via model_fields_set.
    if "hire_date" in fields_set:
        user.hire_date = data.hire_date
    if "exit_date" in fields_set:
        user.exit_date = data.exit_date
    if "probation_days" in fields_set:
        user.probation_days = data.probation_days
    db.commit()
    db.refresh(user)
    return UserOut.model_validate(_to_out(user))


@router.post("/{user_id}/reset-password")
def reset_password(
    user_id: str,
    data: UserResetPassword,
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.password_hash = hash_password(data.new_password)
    db.commit()
    return {"ok": True}


def _to_out(u: User, redact_sensitive: bool = False) -> dict:
    profile_name: Optional[str] = None
    if u.profile_id:
        # Lazy resolution; SQLAlchemy will use the existing session.
        from sqlalchemy.orm import object_session
        sess = object_session(u)
        if sess is not None:
            profile_name = sess.query(Profile.name).filter(Profile.id == u.profile_id).scalar()
    out = {
        "id": u.id,
        "email": u.email,
        "name": u.name,
        "active": u.active,
        "manager_id": u.manager_id,
        "secondary_manager_id": u.secondary_manager_id,
        "gender": u.gender,
        "hire_date": u.hire_date,
        "exit_date": u.exit_date,
        "probation_days": u.probation_days,
        "profile_id": u.profile_id,
        "profile_name": profile_name,
        "created_at": u.created_at,
    }
    if redact_sensitive:
        # Strip HR fields and the manager edge so non-admins don't infer the
        # org chart from a picker call.
        for k in ("manager_id", "secondary_manager_id", "gender", "hire_date", "exit_date", "probation_days"):
            out[k] = None
    return out


def _validate_manager(db: Session, manager_id, exclude_self_id):
    """Resolve and validate a candidate manager_id. Returns the validated id or None."""
    if not manager_id:
        return None
    if manager_id == exclude_self_id:
        raise HTTPException(status_code=400, detail="A user cannot be their own manager")
    m = db.query(User).filter(User.id == manager_id).first()
    if not m:
        raise HTTPException(status_code=400, detail="Manager not found")
    mp = db.query(Profile).filter(Profile.id == m.profile_id).first() if m.profile_id else None
    if not mp or mp.name not in ("Administrator", "Manager"):
        raise HTTPException(status_code=400, detail="Manager must be on the Administrator or Manager profile")
    if not m.active:
        raise HTTPException(status_code=400, detail="Manager is inactive")
    return manager_id


# ─── Public invite-accept endpoints (no auth) ─────────────────────────────
def _load_unused_token(db: Session, token: str) -> UserInviteToken:
    tok = db.query(UserInviteToken).filter(UserInviteToken.token == token).first()
    if not tok:
        raise HTTPException(status_code=404, detail="Invite link is invalid")
    if tok.consumed_at is not None:
        raise HTTPException(status_code=400, detail="Invite has already been used")
    if tok.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Invite has expired — ask your admin for a new link")
    return tok


@router.post("/invite/verify", response_model=UserInviteVerifyOut)
def invite_verify(payload: dict, db: Session = Depends(get_db)):
    """Public: confirms a token is valid and returns just enough info to render
    a 'set your password' page (name + email)."""
    token = (payload or {}).get("token") or ""
    if not token:
        raise HTTPException(status_code=400, detail="Missing token")
    tok = _load_unused_token(db, token)
    user = db.query(User).filter(User.id == tok.user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return UserInviteVerifyOut(email=user.email, name=user.name, expires_at=tok.expires_at)


@router.post("/invite/accept")
def invite_accept(data: UserInviteAccept, db: Session = Depends(get_db)):
    """Public: consumes the token and sets the user's password."""
    tok = _load_unused_token(db, data.token)
    user = db.query(User).filter(User.id == tok.user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.password_hash = hash_password(data.new_password)
    if not user.active:
        user.active = True
    tok.consumed_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True}
