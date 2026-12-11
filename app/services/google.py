"""Google OAuth + scoped client builder.

- OAuth scopes are minimal: gmail.readonly + gmail.send + calendar (events).
- Refresh tokens are stored encrypted; we mint short-lived access tokens on demand.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional
from sqlalchemy.orm import Session

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from app.config import get_settings
from app.models.google_credentials import GoogleCredentials
from app.services.encryption import encrypt, decrypt

settings = get_settings()

SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/calendar.events",
]


def _client_config() -> dict:
    if not settings.google_client_id or not settings.google_client_secret:
        raise RuntimeError("Google OAuth client credentials are not configured")
    return {
        "web": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [settings.google_redirect_uri],
        }
    }


def build_flow(state: Optional[str] = None) -> Flow:
    flow = Flow.from_client_config(
        _client_config(),
        scopes=SCOPES,
        redirect_uri=settings.google_redirect_uri,
        state=state,
    )
    return flow


def upsert_credentials(
    db: Session, *, user_id: str, email: str, refresh_token: str,
    access_token: Optional[str], expires_at: Optional[datetime], scopes: list[str],
) -> GoogleCredentials:
    row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == user_id).first()
    enc_refresh = encrypt(refresh_token)
    if row:
        row.email = email
        row.refresh_token_encrypted = enc_refresh
        row.access_token = access_token
        row.access_token_expires_at = expires_at
        row.scopes = scopes
    else:
        row = GoogleCredentials(
            user_id=user_id,
            email=email,
            refresh_token_encrypted=enc_refresh,
            access_token=access_token,
            access_token_expires_at=expires_at,
            scopes=scopes,
        )
        db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _credentials_for(row: GoogleCredentials) -> Credentials:
    creds = Credentials(
        token=row.access_token,
        refresh_token=decrypt(row.refresh_token_encrypted),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        scopes=row.scopes,
    )
    creds.expiry = (
        row.access_token_expires_at.replace(tzinfo=None)
        if row.access_token_expires_at else None
    )
    return creds


def credentials_for_user(db: Session, user_id: str) -> Credentials:
    row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == user_id).first()
    if not row:
        raise RuntimeError("Google account not connected")
    creds = _credentials_for(row)
    if not creds.valid:
        from google.auth.transport.requests import Request
        creds.refresh(Request())
        row.access_token = creds.token
        row.access_token_expires_at = (
            creds.expiry.replace(tzinfo=timezone.utc) if creds.expiry else None
        )
        db.commit()
    return creds


def gmail_service(db: Session, user_id: str):
    return build("gmail", "v1", credentials=credentials_for_user(db, user_id), cache_discovery=False)


def calendar_service(db: Session, user_id: str):
    return build("calendar", "v3", credentials=credentials_for_user(db, user_id), cache_discovery=False)
