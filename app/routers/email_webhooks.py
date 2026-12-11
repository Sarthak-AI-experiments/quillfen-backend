"""SES bounce/complaint events via an SNS HTTP(S) subscription (Rails phase 4).

Setup (one-time, AWS console or CLI):
  1. SES → configuration set (or identity) → event destination → SNS topic
     for Bounce + Complaint events.
  2. SNS topic → HTTPS subscription to
     {API_PUBLIC_URL}/api/email/ses-events?token={SES_WEBHOOK_TOKEN}
  3. Set SES_WEBHOOK_TOKEN in the environment. Empty token disables the
     endpoint entirely.

Auth is a shared-secret token in the query string, plus SubscribeURL host
validation on confirmation. (Full SNS signature verification is a later
hardening step.) Permanent bounces and complaints land in
email_suppressions; the outbox drain then refuses those addresses.
"""
import json
import logging
from urllib.request import urlopen

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models.email_suppression import EmailSuppression


router = APIRouter(prefix="/email", tags=["Email"])
log = logging.getLogger(__name__)


def _suppress(db: Session, email: str, reason: str, detail: str | None) -> bool:
    email = email.strip().lower()
    if not email:
        return False
    if db.query(EmailSuppression.id).filter(EmailSuppression.email == email).first():
        return False
    db.add(EmailSuppression(email=email, reason=reason, detail=detail))
    log.warning("email suppressed: %s (%s)", email, reason)
    return True


@router.post("/ses-events")
async def ses_events(
    request: Request,
    token: str = Query(default=""),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    expected = (settings.ses_webhook_token or "").strip()
    if not expected or token != expected:
        raise HTTPException(status_code=403, detail="Forbidden")

    try:
        envelope = json.loads(await request.body())
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    mtype = envelope.get("Type")
    if mtype == "SubscriptionConfirmation":
        url = envelope.get("SubscribeURL", "")
        # Only ever call back into AWS SNS itself.
        if url.startswith("https://sns.") and ".amazonaws.com/" in url:
            try:
                urlopen(url, timeout=10)  # noqa: S310 — prefix-validated AWS URL
                log.info("SNS subscription confirmed for SES events")
            except Exception as e:
                log.warning("SNS subscription confirmation failed: %s", e)
        return {"ok": True}

    if mtype != "Notification":
        return {"ok": True, "ignored": mtype}

    try:
        msg = json.loads(envelope.get("Message") or "{}")
    except Exception:
        return {"ok": True, "ignored": "unparseable message"}

    etype = msg.get("eventType") or msg.get("notificationType")
    added = 0
    if etype == "Bounce":
        bounce = msg.get("bounce") or {}
        # Transient bounces (mailbox full, greylisting) resolve themselves —
        # only permanent ones go on the list.
        if bounce.get("bounceType") == "Permanent":
            for rec in bounce.get("bouncedRecipients") or []:
                if _suppress(db, rec.get("emailAddress") or "", "bounce", rec.get("diagnosticCode")):
                    added += 1
    elif etype == "Complaint":
        for rec in (msg.get("complaint") or {}).get("complainedRecipients") or []:
            if _suppress(db, rec.get("emailAddress") or "", "complaint", None):
                added += 1

    if added:
        db.commit()
    return {"ok": True, "suppressed": added}
