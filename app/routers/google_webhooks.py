"""Webhook endpoints that Google calls into.

- POST /google/webhooks/gmail — Pub/Sub push for Gmail mailbox changes.
  Body shape: { "message": { "data": base64({"emailAddress":..., "historyId":...}), ... } }

- POST /google/webhooks/calendar — Calendar push notifications. Channel id + resource
  state arrive in headers; we then re-sync the user's events list.
"""
import base64
import json
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import get_settings
from app.models.google_credentials import GoogleCredentials

router = APIRouter(prefix="/google/webhooks", tags=["Google Webhooks"])
settings = get_settings()


@router.post("/gmail")
async def gmail_push(
    request: Request,
    token: str | None = Query(None),
    db: Session = Depends(get_db),
):
    if settings.google_pubsub_verification_token and token != settings.google_pubsub_verification_token:
        raise HTTPException(status_code=403, detail="Invalid verification token")
    payload = await request.json()
    encoded = (payload.get("message") or {}).get("data")
    if not encoded:
        return {"ok": True}
    decoded = json.loads(base64.b64decode(encoded).decode())
    email_address = decoded.get("emailAddress")
    if not email_address:
        return {"ok": True}

    creds = db.query(GoogleCredentials).filter(GoogleCredentials.email == email_address).first()
    if not creds:
        # Unknown mailbox — ack so Google doesn't retry forever.
        return {"ok": True}

    # Dispatch to Celery so the webhook returns quickly.
    from app.celery_app import sync_gmail_for_user
    sync_gmail_for_user.delay(creds.user_id)
    return {"ok": True}


@router.post("/calendar")
async def calendar_push(
    request: Request,
    x_goog_channel_id: str | None = Header(default=None, alias="X-Goog-Channel-Id"),
    x_goog_resource_id: str | None = Header(default=None, alias="X-Goog-Resource-Id"),
    x_goog_resource_state: str | None = Header(default=None, alias="X-Goog-Resource-State"),
    db: Session = Depends(get_db),
):
    if not x_goog_channel_id:
        return {"ok": True}
    if x_goog_resource_state == "sync":
        return {"ok": True}  # initial handshake

    creds = db.query(GoogleCredentials).filter(
        GoogleCredentials.calendar_channel_id == x_goog_channel_id
    ).first()
    if not creds:
        return {"ok": True}

    from app.celery_app import sync_calendar_for_user
    sync_calendar_for_user.delay(creds.user_id)
    return {"ok": True}
