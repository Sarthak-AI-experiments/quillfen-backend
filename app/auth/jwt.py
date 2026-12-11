import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from jose import JWTError, jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db

settings = get_settings()
security = HTTPBearer()


def _encode(data: dict, expires: timedelta, token_type: str) -> str:
    to_encode = data.copy()
    to_encode.update({
        "exp": datetime.now(timezone.utc) + expires,
        "iat": datetime.now(timezone.utc),
        "token_type": token_type,
        "jti": secrets.token_urlsafe(8),
    })
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_access_token(user_id: str) -> str:
    return _encode(
        {"sub": user_id},
        timedelta(minutes=settings.access_token_expire_minutes),
        "access",
    )


def create_refresh_token(user_id: str) -> str:
    return _encode(
        {"sub": user_id},
        timedelta(days=settings.refresh_token_expire_days),
        "refresh",
    )


def verify_token(token: str, expected_type: str = "access") -> dict:
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
        if payload.get("token_type") != expected_type:
            raise HTTPException(status_code=401, detail="Wrong token type")
        return payload
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> dict:
    from app.models.user import User
    from app.models.permission import Profile

    payload = verify_token(credentials.credentials, expected_type="access")
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid token")

    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.active:
        raise HTTPException(status_code=401, detail="User not found or inactive")

    # Presence, cheaply: one write per user per 15 minutes, not per request.
    # This is what makes the People list's "Last active" honest — long-lived
    # sessions mean login time alone flatters dormant accounts.
    from datetime import datetime, timedelta, timezone as _tz
    now = datetime.now(_tz.utc)
    if user.last_seen_at is None or (now - user.last_seen_at) > timedelta(minutes=15):
        try:
            user.last_seen_at = now
            db.commit()
        except Exception:
            db.rollback()   # presence is best-effort, never a request-killer

    # Resolve profile name once so in-route checks don't re-query.
    profile_name: Optional[str] = None
    if user.profile_id:
        p = db.query(Profile).filter(Profile.id == user.profile_id).first()
        if p:
            profile_name = p.name

    return {
        "id": user.id,
        "email": user.email,
        "theme_pref": user.theme_pref or "auto",
        "phone": user.phone,
        "designation": user.designation,
        "linkedin_url": user.linkedin_url,
        "name": user.name,
        "profile_id": user.profile_id,
        "profile_name": profile_name,
        "is_admin": profile_name == "Administrator",
        "is_candidate": profile_name == "Candidate",
        "active": user.active,
    }


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    """Restrict to users on the Administrator system profile.

    Used for genuinely admin-only operations (user CRUD, custom-field admin,
    permission-set management). Module-level resource guards should prefer
    `require(module, action)` instead.
    """
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


def require_non_candidate(user: dict = Depends(get_current_user)) -> dict:
    """Reject candidates — used on endpoints that should not be reachable
    from the onboarding-only candidate UI."""
    if user["is_candidate"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    return user


# Removed: require_admin_or_manager (use require(module, action, min_scope='team'))
# Removed: require_role (use require(module, action) or check user['profile_name'])
