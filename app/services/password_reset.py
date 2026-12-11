"""Forgot password — a person resets their own Acme One password by email.

The link carries a signed token (our JWT secret, token_type "password_reset")
bound to the account's current password hash, so it stops working the moment
the password changes — a used link can't be used again, and any reset voids
every other outstanding link. It expires after RESET_TTL_MINUTES. No table:
nothing to migrate, nothing secret stored. Asking for a reset never reveals
whether an email has an account, and a successful reset signs the person out
everywhere (all refresh tokens revoked).
"""
import hashlib
import logging
from datetime import datetime, timedelta, timezone

from jose import JWTError, jwt
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.jwt import _encode
from app.auth.password import hash_password
from app.config import get_settings
from app.models.email_outbox import EmailOutbox
from app.models.user import RefreshToken, User
from app.services.email_templates import render_notification

log = logging.getLogger(__name__)

RESET_TTL_MINUTES = 60
TOKEN_TYPE = "password_reset"
# Per account: more requests than this inside the window send nothing more
# (counted from the outbox, which records every reset email queued).
MAX_REQUESTS_PER_WINDOW = 3
REQUEST_WINDOW_MINUTES = 15

INVALID = "This reset link is invalid or has expired. Request a new one."


class ResetError(ValueError):
    pass


def _password_fingerprint(user: User) -> str:
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:24]


def make_token(user: User) -> str:
    return _encode({"sub": user.id, "pwd": _password_fingerprint(user)},
                   timedelta(minutes=RESET_TTL_MINUTES), TOKEN_TYPE)


def build_reset_email(name: str | None, link: str) -> tuple[str, str, str]:
    """Returns (subject, html, text)."""
    first = (name or "").strip().split(" ")[0] or None
    html, text = render_notification(
        audience="candidate",   # branded card, no prefs link — transactional
        heading="Reset your Acme One password",
        recipient_name=first,
        lead="We got a request to reset your password. Choose a new one with the button below.",
        preheader="Choose a new Acme One password",
        cta_url=link,
        cta_label="Reset password",
        note=(f"This link works once and expires in {RESET_TTL_MINUTES} minutes. "
              "If you didn't ask for this, ignore this email — your password stays the same."),
        note_label="Good to know",
        tone="info",
        badge="🔑",
    )
    return "Reset your Acme One password", html, text


def request_reset(db: Session, email: str) -> None:
    """Emails a reset link when `email` belongs to an active account. Silent
    otherwise — the caller always answers the same way."""
    email = email.strip().lower()
    user = db.query(User).filter(func.lower(User.email) == email).first()
    if not user or not user.active:
        return

    since = datetime.now(timezone.utc) - timedelta(minutes=REQUEST_WINDOW_MINUTES)
    recent = db.query(func.count(EmailOutbox.id)).filter(
        EmailOutbox.kind == "password_reset",
        EmailOutbox.recipient_user_id == user.id,
        EmailOutbox.created_at > since,
    ).scalar()
    if recent >= MAX_REQUESTS_PER_WINDOW:
        log.info("password reset: request limit reached for user %s", user.id)
        return

    from app.services.email_outbox import queue_email
    link = f"{get_settings().frontend_url}/reset-password?token={make_token(user)}"
    subject, html, text = build_reset_email(user.name, link)
    queue_email(db, kind="password_reset", to_email=user.email, subject=subject,
                html=html, text=text, user_id=user.id, audience="candidate")
    db.commit()


def verify(db: Session, token: str) -> User:
    settings = get_settings()
    try:
        payload = jwt.decode(token or "", settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    except JWTError:
        raise ResetError(INVALID)
    if payload.get("token_type") != TOKEN_TYPE or not payload.get("sub"):
        raise ResetError(INVALID)
    user = db.query(User).filter(User.id == payload["sub"]).first()
    if not user or not user.active or payload.get("pwd") != _password_fingerprint(user):
        raise ResetError(INVALID)
    return user


def reset_password(db: Session, token: str, new_password: str) -> None:
    user = verify(db, token)
    user.password_hash = hash_password(new_password)   # also voids this and every other link
    # Sign out everywhere: whoever had the old password loses their sessions.
    db.query(RefreshToken).filter(
        RefreshToken.user_id == user.id, RefreshToken.revoked.is_(False),
    ).update({RefreshToken.revoked: True}, synchronize_session=False)
    db.commit()
    log.info("password reset completed for user %s", user.id)
