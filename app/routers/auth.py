from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests

from app.database import get_db
from app.models.user import User, RefreshToken
from app.auth.password import verify_password, hash_password
from app.auth.jwt import (
    create_access_token,
    create_refresh_token,
    verify_token,
    get_current_user,
)
from app.config import get_settings
from app.schemas.auth import (
    LoginRequest,
    GoogleLoginRequest,
    TokenPair,
    RefreshRequest,
    ChangePasswordRequest,
    MeResponse,
    ThemePrefRequest, SignatureRequest,
    ForgotPasswordRequest, ResetTokenRequest, ResetPasswordRequest,
)
from app.routers.careers import RateLimiter, client_ip
from app.services import password_reset

router = APIRouter(prefix="/auth", tags=["Auth"])
settings = get_settings()

# Per caller IP, on top of the per-account limit in services/password_reset.
FORGOT_LIMITER = RateLimiter(limit=10, window_sec=3600)
RESET_LIMITER = RateLimiter(limit=20, window_sec=3600)
FORGOT_REPLY = {
    "ok": True,
    "message": "If an account exists for that email, we've sent a link to reset the password.",
}


def _issue_token_pair(db: Session, user: User) -> TokenPair:
    """Mint an access + refresh token for a user and persist the refresh token.

    Shared by every login path (password, Google SSO) so token issuance and
    refresh-token storage stay identical regardless of how the user authenticated.
    """
    access = create_access_token(user.id)
    refresh = create_refresh_token(user.id)

    db.add(RefreshToken(
        user_id=user.id,
        token=refresh,
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days),
    ))
    db.commit()

    return TokenPair(access_token=access, refresh_token=refresh)


@router.post("/login", response_model=TokenPair)
def login(data: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == data.email.lower()).first()
    if not user or not verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if not user.active:
        raise HTTPException(status_code=403, detail="Account is deactivated")

    return _issue_token_pair(db, user)


def _verify_google_id_token(credential: str) -> dict:
    """Validate a Google ID token and return its verified claims.

    Checks the token signature, audience (our client id), issuer and expiry via
    google-auth, requires a verified email, and — when GOOGLE_SSO_ALLOWED_DOMAINS
    is set — restricts sign-in to the configured Workspace domain(s).
    """
    if not settings.google_client_id:
        raise HTTPException(status_code=503, detail="Google sign-in is not configured")

    try:
        claims = google_id_token.verify_oauth2_token(
            credential,
            google_requests.Request(),
            settings.google_client_id,
        )
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid Google credential")

    if not claims.get("email") or not claims.get("email_verified"):
        raise HTTPException(status_code=401, detail="Google account email is not verified")

    allowed = {
        d.strip().lower()
        for d in settings.google_sso_allowed_domains.split(",")
        if d.strip()
    }
    if allowed:
        # Prefer the hosted-domain claim; fall back to the (verified) email domain.
        domain = (claims.get("hd") or claims["email"].rsplit("@", 1)[-1]).lower()
        if domain not in allowed:
            raise HTTPException(
                status_code=403,
                detail="This Google account is not permitted to sign in",
            )

    return claims


@router.post("/google", response_model=TokenPair)
def google_login(data: GoogleLoginRequest, db: Session = Depends(get_db)):
    claims = _verify_google_id_token(data.credential)
    email = claims["email"].lower()

    user = db.query(User).filter(User.email == email).first()
    if not user:
        raise HTTPException(
            status_code=403,
            detail="No account found for this Google email. Contact your administrator.",
        )
    if not user.active:
        raise HTTPException(status_code=403, detail="Account is deactivated")

    return _issue_token_pair(db, user)


@router.post("/refresh", response_model=TokenPair)
def refresh(data: RefreshRequest, db: Session = Depends(get_db)):
    payload = verify_token(data.refresh_token, expected_type="refresh")
    user_id = payload.get("sub")

    stored = db.query(RefreshToken).filter(RefreshToken.token == data.refresh_token).first()
    if not stored or stored.revoked or stored.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.active:
        raise HTTPException(status_code=401, detail="User not found or inactive")

    # Rotate refresh token
    stored.revoked = True
    new_refresh = create_refresh_token(user.id)
    db.add(RefreshToken(
        user_id=user.id,
        token=new_refresh,
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days),
    ))
    db.commit()

    access = create_access_token(user.id)
    return TokenPair(access_token=access, refresh_token=new_refresh)


@router.post("/logout")
def logout(data: RefreshRequest, db: Session = Depends(get_db)):
    stored = db.query(RefreshToken).filter(RefreshToken.token == data.refresh_token).first()
    if stored:
        stored.revoked = True
        db.commit()
    return {"ok": True}


@router.get("/me", response_model=MeResponse)
def me(current: dict = Depends(get_current_user)):
    return MeResponse(**current)


@router.patch("/me/theme", response_model=MeResponse)
def set_theme(
    data: ThemePrefRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    if data.theme_pref not in ("light", "dark", "auto"):
        raise HTTPException(status_code=400, detail="theme_pref must be light, dark or auto")
    user = db.query(User).filter(User.id == current["id"]).first()
    user.theme_pref = data.theme_pref
    db.commit()
    return MeResponse(**{**current, "theme_pref": data.theme_pref})


@router.post("/change-password")
def change_password(
    data: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    user = db.query(User).filter(User.id == current["id"]).first()
    if not verify_password(data.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    user.password_hash = hash_password(data.new_password)
    db.commit()
    return {"ok": True}


@router.patch("/me/signature", response_model=MeResponse)
def update_my_signature(
    data: SignatureRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """The two signature fields a person owns themselves — phone and LinkedIn.
    Name and designation stay HR's (People)."""
    user = db.query(User).filter(User.id == current["id"]).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if data.phone is not None:
        user.phone = data.phone.strip() or None
    if data.linkedin_url is not None:
        url = data.linkedin_url.strip()
        if url and not url.startswith(("http://", "https://")):
            url = "https://" + url
        user.linkedin_url = url or None
    db.commit()
    return MeResponse(**{**current, "phone": user.phone, "linkedin_url": user.linkedin_url})


@router.post("/forgot-password")
def forgot_password(data: ForgotPasswordRequest, request: Request, db: Session = Depends(get_db)):
    """Public: email a reset link. Same answer whether or not the account
    exists, so it can't be used to discover who has one."""
    ip = client_ip(request)
    if not FORGOT_LIMITER.allow(ip):
        raise HTTPException(status_code=429, detail="Too many requests. Please try again later.")
    password_reset.request_reset(db, data.email)
    return FORGOT_REPLY


@router.post("/reset-password/verify")
def reset_password_verify(data: ResetTokenRequest, request: Request, db: Session = Depends(get_db)):
    """Public: is this reset link still usable? Returns the email it's for."""
    if not RESET_LIMITER.allow(client_ip(request)):
        raise HTTPException(status_code=429, detail="Too many requests. Please try again later.")
    try:
        user = password_reset.verify(db, data.token)
    except password_reset.ResetError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"email": user.email}


@router.post("/reset-password")
def reset_password(data: ResetPasswordRequest, request: Request, db: Session = Depends(get_db)):
    """Public: set a new password with a reset link (used once)."""
    if not RESET_LIMITER.allow(client_ip(request)):
        raise HTTPException(status_code=429, detail="Too many requests. Please try again later.")
    try:
        password_reset.reset_password(db, data.token, data.new_password)
    except password_reset.ResetError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}
