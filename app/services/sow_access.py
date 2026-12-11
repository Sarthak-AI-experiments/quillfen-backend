"""Confidential SOWs (team ask, 2026-09-22).

Client SOWs are visible only to an email allowlist (`SOW_ALLOWED_EMAILS`), Administrator included or not.
An allow-listed person unlocks with a one-time 6-digit code emailed to their own address (10 minutes, 5 tries);
the unlock is a signed token good for `SOW_UNLOCK_MINUTES` (default 30) and bound to that user. Every request,
unlock and download lands in the activity log on the deployment.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.user import User
from app.services.activity import log as log_activity
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification

AUDIENCE = "sow-unlock"
CODE_MINUTES = 10
MAX_TRIES = 5


def allowed_emails() -> set[str]:
    return {a.strip().lower() for a in (get_settings().sow_allowed_emails or "").split(",") if a.strip()}


def is_allowed(db: Session, user_id: str) -> bool:
    u = db.query(User).filter(User.id == user_id).first()
    return bool(u and (u.email or "").lower() in allowed_emails())


def require_allowed(db: Session, user_id: str) -> User:
    u = db.query(User).filter(User.id == user_id).first()
    if not u or (u.email or "").lower() not in allowed_emails():
        raise HTTPException(status_code=403, detail="SOWs are confidential and limited to the resource-management team")
    return u


def _code_hash(user_id: str, code: str) -> str:
    return hashlib.sha256(f"{user_id}:{code}".encode()).hexdigest()


def send_code(db: Session, user: User, deployment_id: Optional[str]) -> dict:
    code = f"{secrets.randbelow(1_000_000):06d}"
    user.sow_code_hash = _code_hash(user.id, code)
    user.sow_code_expires_at = datetime.now(timezone.utc) + timedelta(minutes=CODE_MINUTES)
    user.sow_code_attempts = 0
    html, text = render_notification(
        audience="internal", recipient_name=(user.name or "").split(" ")[0] or None,
        heading="Your SOW access code",
        lead=f"Enter this code in Acme One to open client SOWs for the next {get_settings().sow_unlock_minutes} minutes. It is valid for {CODE_MINUTES} minutes.",
        stat=(code, "access code"), preheader=f"Code {code} — valid {CODE_MINUTES} minutes",
        note="If you did not ask for this, ignore it; nothing opens without the code.", tone="info", badge="🔐",
    )
    queue_email(db, kind="sow_code", to_email=user.email, subject=f"{code} is your SOW access code", html=html, text=text, user_id=user.id)
    log_activity(db, entity_type="deployment", entity_id=deployment_id or "-", action="sow_code_sent", actor_id=user.id, payload={"to": user.email})
    return {"sent_to": user.email[:2] + "•••" + user.email[user.email.index("@"):], "expires_in_min": CODE_MINUTES}


def unlock(db: Session, user: User, code: str, deployment_id: Optional[str]) -> dict:
    now = datetime.now(timezone.utc)
    if not user.sow_code_hash or not user.sow_code_expires_at or user.sow_code_expires_at < now:
        raise HTTPException(status_code=400, detail="The code has expired — request a new one")
    if (user.sow_code_attempts or 0) >= MAX_TRIES:
        raise HTTPException(status_code=429, detail="Too many wrong codes — request a new one")
    if _code_hash(user.id, code.strip()) != user.sow_code_hash:
        user.sow_code_attempts = (user.sow_code_attempts or 0) + 1
        db.commit()
        raise HTTPException(status_code=400, detail="That code is not right")
    user.sow_code_hash = None; user.sow_code_expires_at = None; user.sow_code_attempts = 0
    s = get_settings()
    exp = now + timedelta(minutes=s.sow_unlock_minutes)
    token = jwt.encode({"uid": user.id, "aud": AUDIENCE, "exp": exp}, s.jwt_secret_key, algorithm=s.jwt_algorithm)
    log_activity(db, entity_type="deployment", entity_id=deployment_id or "-", action="sow_unlocked", actor_id=user.id, payload={"minutes": s.sow_unlock_minutes})
    return {"token": token, "expires_at": exp}


def verify_unlock(token: Optional[str], user_id: str) -> bool:
    if not token:
        return False
    s = get_settings()
    try:
        payload = jwt.decode(token, s.jwt_secret_key, algorithms=[s.jwt_algorithm], audience=AUDIENCE)
    except JWTError:
        return False
    return payload.get("uid") == user_id
