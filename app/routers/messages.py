from typing import List, Optional
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import filter_by_scope
from app.config import get_settings
from app.models.message import Message
from app.models.message_attachment import MessageAttachment
from app.models.google_credentials import GoogleCredentials
from app.models.candidate import Candidate
from app.models.lead import Lead
from app.models.company import Company
from app.services.gmail import send_message, sync_user_history, fetch_attachment_url
from app.services.google import gmail_service
from app.schemas.message import SendMessageRequest, MessageOut, AttachmentOut

router = APIRouter(prefix="/messages", tags=["Messages"])
settings = get_settings()


# Map entity_type values used by messages to (Model, module, owner_column).
# Anything not listed here is gated to the linked entity's owner being the caller.
_ENTITY_GATES = {
    "candidate": (Candidate, "candidates", Candidate.owner_id),
    "lead": (Lead, "leads", Lead.owner_id),
    "company": (Company, "companies", Company.owner_id),
}


def _assert_entity_visible(
    db: Session, user_id: str, entity_type: str, entity_id: str,
) -> None:
    """Return 404 unless the caller can view the linked entity under their scope."""
    gate = _ENTITY_GATES.get(entity_type)
    if not gate:
        # Unknown entity type — refuse rather than leak.
        raise HTTPException(status_code=404, detail="Not found")
    Model, module, owner_col = gate
    q = db.query(Model).filter(Model.id == entity_id, Model.deleted_at.is_(None))
    q = filter_by_scope(
        q, db=db, user_id=user_id,
        module=module, action="view", owner_column=owner_col,
    )
    if not q.first():
        raise HTTPException(status_code=404, detail="Not found")


def _to_out(m: Message, attachments: list[MessageAttachment] | None = None) -> MessageOut:
    return MessageOut(
        id=m.id,
        gmail_message_id=m.gmail_message_id,
        gmail_thread_id=m.gmail_thread_id,
        direction=m.direction,
        from_address=m.from_address,
        to_addresses=m.to_addresses,
        cc_addresses=m.cc_addresses,
        bcc_addresses=m.bcc_addresses,
        subject=m.subject,
        snippet=m.snippet,
        body_text=m.body_text,
        body_html=m.body_html,
        entity_type=m.entity_type,
        entity_id=m.entity_id,
        sent_at=m.sent_at,
        received_at=m.received_at,
        created_at=m.created_at,
        attachments=[
            AttachmentOut(id=a.id, name=a.name, content_type=a.content_type,
                          size_bytes=a.size_bytes, cached=bool(a.s3_key))
            for a in (attachments or [])
        ],
    )


@router.get("", response_model=List[MessageOut])
def list_(
    entity_type: str = Query(...),
    entity_id: str = Query(...),
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    _assert_entity_visible(db, current["id"], entity_type, entity_id)
    rows = (
        db.query(Message)
        .filter(Message.entity_type == entity_type, Message.entity_id == entity_id)
        .order_by(Message.created_at.desc())
        .limit(200)
        .all()
    )
    if not rows:
        return []
    ids = [r.id for r in rows]
    atts = db.query(MessageAttachment).filter(MessageAttachment.message_id.in_(ids)).all()
    by_msg: dict[str, list[MessageAttachment]] = {}
    for a in atts:
        by_msg.setdefault(a.message_id, []).append(a)
    return [_to_out(r, by_msg.get(r.id, [])) for r in rows]


@router.post("/send", response_model=MessageOut)
def send(
    body: SendMessageRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    if body.entity_type and body.entity_id:
        _assert_entity_visible(db, current["id"], body.entity_type, body.entity_id)
    try:
        msg = send_message(
            db,
            user_id=current["id"],
            to=body.to,
            cc=body.cc,
            bcc=body.bcc,
            subject=body.subject,
            body_text=body.body_text,
            body_html=body.body_html,
            in_reply_to=body.in_reply_to,
            thread_id=body.thread_id,
            entity_type=body.entity_type,
            entity_id=body.entity_id,
            attachments=[a.model_dump() for a in body.attachments] if body.attachments else None,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))
    atts = db.query(MessageAttachment).filter(MessageAttachment.message_id == msg.id).all()
    return _to_out(msg, atts)


@router.get("/attachments/{attachment_id}/download")
def download_attachment(
    attachment_id: str,
    inline: bool = False,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    # Resolve the parent message to enforce entity-level visibility before
    # handing out a presigned URL.
    att = db.query(MessageAttachment).filter(MessageAttachment.id == attachment_id).first()
    if not att:
        raise HTTPException(status_code=404, detail="Not found")
    msg = db.query(Message).filter(Message.id == att.message_id).first()
    if not msg:
        raise HTTPException(status_code=404, detail="Not found")
    if msg.entity_type and msg.entity_id:
        _assert_entity_visible(db, current["id"], msg.entity_type, msg.entity_id)
    try:
        url = fetch_attachment_url(db, attachment_id=attachment_id, inline=inline)
    except RuntimeError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"url": url}


@router.post("/sync")
def sync_now(
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    """Manual sync trigger — useful for dev when Pub/Sub isn't wired up."""
    try:
        n = sync_user_history(db, current["id"])
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"new_messages": n}


@router.post("/watch/start")
def watch_start(
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    """Register a Gmail watch on the user's INBOX. Pub/Sub topic must be set in env.

    Watches expire after 7 days; the Celery beat schedule re-issues this daily.
    """
    if not settings.google_pubsub_topic:
        raise HTTPException(status_code=400, detail="GOOGLE_PUBSUB_TOPIC not configured")
    svc = gmail_service(db, current["id"])
    resp = svc.users().watch(userId="me", body={
        "topicName": settings.google_pubsub_topic,
        "labelIds": ["INBOX"],
    }).execute()
    row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == current["id"]).first()
    if row:
        row.gmail_history_id = str(resp["historyId"])
        # expiration is ms since epoch
        if "expiration" in resp:
            row.gmail_watch_expires_at = datetime.fromtimestamp(int(resp["expiration"]) / 1000, tz=timezone.utc)
        db.commit()
    return {"history_id": resp.get("historyId"), "expires_at": row.gmail_watch_expires_at}


@router.post("/watch/stop")
def watch_stop(
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    svc = gmail_service(db, current["id"])
    svc.users().stop(userId="me").execute()
    row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == current["id"]).first()
    if row:
        row.gmail_watch_expires_at = None
        db.commit()
    return {"ok": True}
