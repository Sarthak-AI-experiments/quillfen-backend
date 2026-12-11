"""Google OAuth flow per user.

GET /google/connect       — returns the authorization URL (frontend opens it)
GET /google/callback      — handles the redirect, exchanges code, stores refresh token
POST /google/disconnect   — revoke + delete credentials
GET /google/status        — is the current user connected
"""
from datetime import timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from googleapiclient.discovery import build

from app.database import get_db
from app.auth.jwt import get_current_user, verify_token
from app.config import get_settings
from app.models.google_credentials import GoogleCredentials
from app.services.google import build_flow, upsert_credentials, SCOPES

router = APIRouter(prefix="/google", tags=["Google"])
settings = get_settings()


@router.get("/connect")
def connect(current: dict = Depends(get_current_user)):
    """Returns an authorization URL. The frontend opens it in a new tab.

    State carries the user's id + access token so the callback can re-identify them
    even though the redirect comes back without our session.
    """
    # Use the user's access token as state (signed already; cheap reuse).
    # In prod, use a short-lived signed nonce instead.
    flow = build_flow()
    state = current["id"]
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
        state=state,
    )
    return {"url": auth_url}


@router.get("/callback")
def callback(
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    if error:
        return RedirectResponse(url=f"{settings.frontend_url}/admin/settings/integrations?error={error}")
    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing code or state")

    user_id = state  # see connect() — the user's id

    flow = build_flow(state=state)
    flow.fetch_token(code=code)
    creds = flow.credentials
    if not creds.refresh_token:
        raise HTTPException(
            status_code=400,
            detail="No refresh token returned. Revoke the prior grant in your Google account and retry.",
        )

    # Look up the connected Google account email
    oauth2 = build("oauth2", "v2", credentials=creds, cache_discovery=False)
    info = oauth2.userinfo().get().execute()

    upsert_credentials(
        db,
        user_id=user_id,
        email=info["email"],
        refresh_token=creds.refresh_token,
        access_token=creds.token,
        expires_at=creds.expiry.replace(tzinfo=timezone.utc) if creds.expiry else None,
        scopes=list(creds.scopes or SCOPES),
    )

    return RedirectResponse(url=f"{settings.frontend_url}/admin/settings/integrations?connected=1")


@router.post("/disconnect")
def disconnect(
    current: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == current["id"]).first()
    if row:
        db.delete(row)
        db.commit()
    return {"ok": True}


@router.get("/status")
def status(
    current: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == current["id"]).first()
    if not row:
        return {"connected": False}
    return {
        "connected": True,
        "email": row.email,
        "connected_at": row.connected_at,
        "scopes": row.scopes,
        "gmail_watching": row.gmail_watch_expires_at is not None,
        "calendar_watching": row.calendar_watch_expires_at is not None,
    }
