"""Gmail send + sync.

- send_message: builds RFC822, sends via the user's Gmail, persists a Message row.
- sync_user_inbox: pulls new messages since the last historyId, persists rows,
  matches inbound mail to leads/companies/candidates by email address, logs activity.
"""
import base64
import email.utils
import mimetypes
from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders
from typing import Optional
from sqlalchemy.orm import Session

from app.models.message import Message
from app.models.message_attachment import MessageAttachment
from app.models.google_credentials import GoogleCredentials
from app.models.lead import Lead
from app.models.company import Company
from app.models.candidate import Candidate
from app.services.google import gmail_service
from app.services.activity import log as log_activity
from app.services import s3 as s3svc


def send_message(
    db: Session,
    *,
    user_id: str,
    to: list[str],
    subject: str,
    body_text: Optional[str] = None,
    body_html: Optional[str] = None,
    cc: Optional[list[str]] = None,
    bcc: Optional[list[str]] = None,
    in_reply_to: Optional[str] = None,        # gmail message id
    thread_id: Optional[str] = None,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    attachments: Optional[list[dict]] = None,  # [{s3_key, name, content_type?}]
) -> Message:
    if not body_text and not body_html:
        raise ValueError("body_text or body_html is required")

    creds_row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == user_id).first()
    if not creds_row:
        raise RuntimeError("Google account not connected")

    if body_html and body_text:
        body_msg: MIMEText | MIMEMultipart = MIMEMultipart("alternative")
        body_msg.attach(MIMEText(body_text, "plain"))
        body_msg.attach(MIMEText(body_html, "html"))
    elif body_html:
        body_msg = MIMEText(body_html, "html")
    else:
        body_msg = MIMEText(body_text or "", "plain")

    # Wrap in a "mixed" container if there are attachments.
    if attachments:
        msg: MIMEMultipart = MIMEMultipart("mixed")
        msg.attach(body_msg)
        for att in attachments:
            s3_key = att["s3_key"]
            name = att.get("name") or s3_key.rsplit("/", 1)[-1]
            ctype = att.get("content_type") or mimetypes.guess_type(name)[0] or "application/octet-stream"
            data = s3svc.get_object_bytes(s3_key)
            maintype, _, subtype = ctype.partition("/")
            part = MIMEBase(maintype or "application", subtype or "octet-stream")
            part.set_payload(data)
            encoders.encode_base64(part)
            part.add_header("Content-Disposition", f'attachment; filename="{name}"')
            msg.attach(part)
    else:
        msg = body_msg

    msg["From"] = creds_row.email
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    body: dict = {"raw": raw}
    if thread_id:
        body["threadId"] = thread_id

    svc = gmail_service(db, user_id)
    sent = svc.users().messages().send(userId="me", body=body).execute()

    record = Message(
        gmail_message_id=sent["id"],
        gmail_thread_id=sent.get("threadId"),
        direction="outbound",
        from_address=creds_row.email,
        to_addresses=to,
        cc_addresses=cc,
        bcc_addresses=bcc,
        subject=subject,
        snippet=(body_text or "")[:200],
        body_text=body_text,
        body_html=body_html,
        entity_type=entity_type,
        entity_id=entity_id,
        sent_at=datetime.now(timezone.utc),
        created_by=user_id,
        user_id=user_id,
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    if attachments:
        for att in attachments:
            db.add(MessageAttachment(
                message_id=record.id,
                name=att.get("name") or att["s3_key"].rsplit("/", 1)[-1],
                content_type=att.get("content_type"),
                size_bytes=att.get("size_bytes"),
                s3_key=att["s3_key"],
            ))
        db.commit()

    if entity_type and entity_id:
        log_activity(db, entity_type=entity_type, entity_id=entity_id,
                     action="email_sent", actor_id=user_id,
                     payload={"message_id": record.id, "subject": subject, "to": to})
    return record


# ── inbound sync ──────────────────────────────────────────────────────────


def _decode_part(part) -> tuple[str, str]:
    """Return (text, html) extracted from a gmail message payload."""
    text, html = "", ""
    if "parts" in part:
        for sub in part["parts"]:
            t, h = _decode_part(sub)
            text = text or t
            html = html or h
        return text, html
    body = part.get("body", {})
    data = body.get("data")
    if not data:
        return text, html
    decoded = base64.urlsafe_b64decode(data.encode()).decode(errors="replace")
    mime = part.get("mimeType", "")
    if mime == "text/plain":
        text = decoded
    elif mime == "text/html":
        html = decoded
    return text, html


def _collect_attachment_parts(part, out: list) -> None:
    """Walk the payload tree collecting attachment metadata."""
    filename = part.get("filename")
    body = part.get("body", {})
    if filename and body.get("attachmentId"):
        out.append({
            "name": filename,
            "content_type": part.get("mimeType"),
            "size_bytes": body.get("size"),
            "gmail_attachment_id": body["attachmentId"],
        })
    for sub in part.get("parts", []):
        _collect_attachment_parts(sub, out)


def _match_entity(db: Session, address: str) -> tuple[Optional[str], Optional[str]]:
    addr = address.lower().strip()
    if not addr:
        return None, None
    # Lead
    lead = db.query(Lead.id).filter(Lead.primary_email == addr, Lead.deleted_at.is_(None)).first()
    if lead:
        return "lead", lead[0]
    # Company
    comp = db.query(Company.id).filter(Company.primary_email == addr, Company.deleted_at.is_(None)).first()
    if comp:
        return "company", comp[0]
    # Candidate
    cand = db.query(Candidate.id).filter(Candidate.primary_email == addr, Candidate.deleted_at.is_(None)).first()
    if cand:
        return "candidate", cand[0]
    return None, None


def _store_message(db: Session, *, user_id: str, gmail_msg: dict) -> Optional[Message]:
    gmail_id = gmail_msg["id"]
    if db.query(Message).filter(Message.gmail_message_id == gmail_id).first():
        return None  # idempotent

    payload = gmail_msg.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    from_addr = email.utils.parseaddr(headers.get("from", ""))[1].lower()
    to_addrs = [email.utils.parseaddr(a)[1].lower() for a in headers.get("to", "").split(",") if a.strip()]
    cc_addrs = [email.utils.parseaddr(a)[1].lower() for a in headers.get("cc", "").split(",") if a.strip()]
    subject = headers.get("subject", "")
    text, html = _decode_part(payload)

    direction = "inbound"
    creds = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == user_id).first()
    mailbox = (creds.email if creds else "").lower()
    if mailbox and from_addr == mailbox:
        direction = "outbound"

    # Match by from (inbound) or to (outbound)
    match_type = match_id = None
    if direction == "inbound":
        match_type, match_id = _match_entity(db, from_addr)
    else:
        for addr in to_addrs:
            match_type, match_id = _match_entity(db, addr)
            if match_type:
                break

    received_at = None
    if "internalDate" in gmail_msg:
        received_at = datetime.fromtimestamp(int(gmail_msg["internalDate"]) / 1000, tz=timezone.utc)

    rec = Message(
        gmail_message_id=gmail_id,
        gmail_thread_id=gmail_msg.get("threadId"),
        direction=direction,
        from_address=from_addr,
        to_addresses=to_addrs,
        cc_addresses=cc_addrs,
        subject=subject,
        snippet=gmail_msg.get("snippet"),
        body_text=text or None,
        body_html=html or None,
        entity_type=match_type,
        entity_id=match_id,
        sent_at=received_at if direction == "outbound" else None,
        received_at=received_at if direction == "inbound" else None,
        user_id=user_id,
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)

    # Capture attachment refs (lazy fetch — we download on demand).
    att_parts: list[dict] = []
    _collect_attachment_parts(payload, att_parts)
    for a in att_parts:
        db.add(MessageAttachment(
            message_id=rec.id,
            name=a["name"],
            content_type=a.get("content_type"),
            size_bytes=a.get("size_bytes"),
            s3_key="",  # filled when user downloads
            gmail_attachment_id=a["gmail_attachment_id"],
        ))
    if att_parts:
        db.commit()

    if match_type and match_id:
        log_activity(
            db, entity_type=match_type, entity_id=match_id,
            action="email_received" if direction == "inbound" else "email_sent",
            actor_id=user_id,
            payload={"message_id": rec.id, "subject": subject, "from": from_addr},
        )
        # Stop the outreach sequence when a lead replies, and advance the lead
        # to ENGAGED (M3 / state machine). Cadences retired 2026-09-10.
        if direction == "inbound" and match_type == "lead":
            from app.services.sequence_engine import stop_sequence_on_reply
            from app.models.lead import Lead as _Lead
            from app.services import state_machine as _sm
            stop_sequence_on_reply(db, lead_id=match_id)
            _lead = db.query(_Lead).filter(_Lead.id == match_id, _Lead.deleted_at.is_(None)).first()
            if _lead and _lead.state in ("CONTACTED", "IN_FOLLOW_UP"):
                try:
                    _sm.transition(db, kind="lead", entity=_lead, to_state="ENGAGED",
                                   user_id=None, reason="inbound email reply")
                except _sm.TransitionError:
                    pass
    return rec


def fetch_attachment_url(db: Session, *, attachment_id: str, inline: bool = False) -> str:
    """Return a presigned download URL. Lazily caches the body to S3 the first time."""
    att = db.query(MessageAttachment).filter(MessageAttachment.id == attachment_id).first()
    if not att:
        raise RuntimeError("Attachment not found")
    msg = db.query(Message).filter(Message.id == att.message_id).first()
    if not msg:
        raise RuntimeError("Parent message gone")

    if not att.s3_key:
        if not (msg.user_id and att.gmail_attachment_id):
            raise RuntimeError("Cannot fetch attachment: missing source")
        svc = gmail_service(db, msg.user_id)
        resp = svc.users().messages().attachments().get(
            userId="me", messageId=msg.gmail_message_id, id=att.gmail_attachment_id,
        ).execute()
        data = base64.urlsafe_b64decode(resp["data"].encode())
        key = f"messages/{msg.id}/{att.id}-{att.name.replace('/', '_')}"
        s3svc.put_object_bytes(key, data, content_type=att.content_type)
        att.s3_key = key
        if not att.size_bytes:
            att.size_bytes = len(data)
        db.commit()
    return s3svc.presign_get(att.s3_key, att.name, inline=inline)


def sync_user_history(db: Session, user_id: str) -> int:
    """Pull new messages using Gmail history API since the last stored historyId.
    On first run (no historyId), seeds the watermark from profile.
    Returns count of new messages stored.
    """
    svc = gmail_service(db, user_id)
    creds_row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == user_id).first()
    if not creds_row:
        return 0

    if not creds_row.gmail_history_id:
        profile = svc.users().getProfile(userId="me").execute()
        creds_row.gmail_history_id = str(profile["historyId"])
        db.commit()
        return 0

    new_ids: list[str] = []
    page_token = None
    while True:
        resp = svc.users().history().list(
            userId="me",
            startHistoryId=creds_row.gmail_history_id,
            historyTypes=["messageAdded"],
            pageToken=page_token,
        ).execute()
        for h in resp.get("history", []):
            for m in h.get("messagesAdded", []):
                msg = m.get("message", {})
                if msg.get("id"):
                    new_ids.append(msg["id"])
        page_token = resp.get("nextPageToken")
        if not page_token:
            new_history_id = resp.get("historyId") or creds_row.gmail_history_id
            creds_row.gmail_history_id = str(new_history_id)
            db.commit()
            break

    stored = 0
    for gid in set(new_ids):
        full = svc.users().messages().get(userId="me", id=gid, format="full").execute()
        if _store_message(db, user_id=user_id, gmail_msg=full) is not None:
            stored += 1
    return stored
