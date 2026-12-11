"""A recruiter replying to a vendor's question, by email.

This closes a conversation that was half-captured. A vendor could already reach
the recruiter — the poller files their message onto the share — but the
recruiter could not answer back through the system. They opened the app, or
started a fresh email the app never saw, and the thread ended in someone's
Sent folder.

This is the one reply type with real blast radius: it does not just write to
the database, it SENDS MAIL TO AN EXTERNAL PARTY in the company's name. So it
carries a check the internal handlers do not need — the sender address must be
one we expect. The token still decides authority (a forged From cannot mint
one), but a token that leaks must not become a way to email a vendor as Acme.

What it deliberately does not do: no attachments outbound. Forwarding whatever
a recruiter attached to an external party is a data-leak shape — the wrong
file attached in haste reaches a third party with no undo. Rate sheets and JDs
go through the portal, which is auditable.
"""
import logging
from datetime import datetime, timezone
from email.utils import parseaddr
from typing import Optional

from sqlalchemy.orm import Session

from app.models.jd import JobDescription
from app.models.user import User
from app.models.vendor_share import JDVendorShare
from app.services.activity import log as log_activity
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.inbound_router import register
from app.services.vendor_inbound import _decode
from app.routers.vendor_shares import REPLY_DOMAIN
from app.services.vendor_reply_tokens import is_expired, make_reply_token

log = logging.getLogger(__name__)


def _sender_addresses(msg) -> list[str]:
    """Every address the message claims to be from, lowercased."""
    out = []
    for header in ("From", "Reply-To", "Sender"):
        for raw in msg.get_all(header, []):
            addr = parseaddr(_decode(raw))[1]
            if addr:
                out.append(addr.strip().lower())
    return out


@register("vendor_message")
def handle_vendor_reply(db: Session, row, body: str, msg) -> dict:
    """Send the recruiter's reply to the vendor and record it on the share."""
    user = db.query(User).filter(User.id == row.actor_id, User.active.is_(True)).first()
    if not user:
        log.info("vendor reply from inactive/unknown actor %s", row.actor_id)
        return {"status": "skipped", "reason": "inactive_actor"}

    # Belt and braces, only here: the token already proves authority, but this
    # action reaches outside the company. A message whose From is not the
    # recruiter we minted for does not get to speak as us.
    senders = _sender_addresses(msg)
    if user.email and user.email.strip().lower() not in senders:
        log.warning(
            "vendor reply sender mismatch: token actor=%s claimed=%s", user.email, senders,
        )
        return {"status": "skipped", "reason": "sender_mismatch"}

    share = (
        db.query(JDVendorShare)
        .filter(JDVendorShare.id == row.entity_id, JDVendorShare.deleted_at.is_(None))
        .first()
    )
    if not share:
        return {"status": "skipped", "reason": "share_gone"}
    if not share.contact_email:
        return {"status": "skipped", "reason": "no_vendor_email"}
    # A dead share is a dead conversation. Resend mints a fresh link and is the
    # supported way to restart it.
    if is_expired(share.reply_expires_at):
        log.info("vendor reply on an expired share %s", share.id)
        return {"status": "skipped", "reason": "share_expired"}

    jd = db.query(JobDescription).filter(JobDescription.id == share.jd_id).first()
    if not jd or jd.deleted_at is not None:
        return {"status": "skipped", "reason": "requirement_gone"}

    # The vendor's raw token is not recoverable (only its hash is stored), so
    # this email cannot re-use their existing address. Mint a fresh one and
    # rotate the share onto it, so the vendor's answer to THIS message routes
    # normally. Their older link stops working — the same trade-off Resend
    # already makes, and the alternative is a reply the app never sees.
    token, token_hash, expires_at = make_reply_token()
    share.reply_token_hash = token_hash
    share.reply_expires_at = expires_at
    reply_to = f"jd-{token}@{REPLY_DOMAIN}"

    html, text = render_notification(
        heading=share.sent_title or jd.title,
        lead=(
            f"{user.name or 'The recruiter'} replied to your message. "
            "You can reply to this email."
        ),
        note=body,
        note_label=f"From {user.name or 'Acme'}",
        recipient_name=share.contact_name,
        tone="info",
        badge="💬",
        kind_label="Requirement",
    )
    queue_email(
        db,
        kind="vendor_recruiter_reply",
        to_email=share.contact_email,
        subject=f"Re: Requirement: {share.sent_title or jd.title}",
        html=html,
        text=text,
        entity_type="job_description",
        entity_id=jd.id,
        reply_to=reply_to,
        # Keyed on the freshly minted token, NOT on row.id: the reply token is
        # reusable, so row.id is the same for a recruiter's second reply and
        # the outbox would silently swallow it.
        dedupe_key=f"vendor-recruiter-reply:{token_hash[:16]}",
    )

    stamp = datetime.now(timezone.utc).strftime("%b %d")
    who = user.name or "Recruiter"
    entry = f"[{stamp}] {who} → vendor: {body}"
    share.response_note = f"{(share.response_note or '').strip()}\n\n{entry}".strip()

    log_activity(
        db, entity_type="job_description", entity_id=jd.id,
        action="vendor_replied_by_recruiter", actor_id=user.id,
        payload={"vendor_share_id": share.id, "via": "email"},
    )
    log.info("recruiter reply emailed to vendor: share=%s user=%s", share.id, user.id)
    return {
        "status": "filed",
        "purpose": "vendor_message",
        "share_id": share.id,
        "to": share.contact_email,
    }

