"""Sending an NDA / MSA to a vendor, and filing the signed copy that comes back.

The whole point is that neither end is manual (Satish, 2026-08-29). A recruiter
clicks "Send NDA"; the app fills the template, attaches it, and mails it from
the system address with a tokenised reply-to. The vendor hits reply with the
signed copy attached, and it files itself as a Document on that vendor with
`signed_at` stamped and the warning cleared. Nobody attaches a file to a
personal email, and nobody downloads one from their inbox to re-upload it.

Authority is the token in the REPLY ADDRESS, not the sender — the same model
the vendor float uses. Vendors forward these to their legal team routinely, so
a signed copy coming back from someone we never mailed is the normal case, not
an attack. The token identifies the vendor and the kind; that is all it can do.

Sent through the OUTBOX (since 2026-08-29): the drain applies the suppression
list, the EMAIL_ALLOWLIST guard, the List-Unsubscribe header and retries — all
of which the old direct send silently bypassed. The original reason for
sending directly ("the outbox has nowhere to put a file") stopped being true
when queue_email grew attachments.
"""
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.agreement_template import TEMPLATE_KINDS
from app.models.company import Company
from app.models.document import Document
from app.models.user import User
from app.services import agreements as agr
from app.services import s3 as s3svc
from app.services.activity import log as log_activity
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.inbound_router import register
from app.services.inbound_tokens import mint
from app.services.notifications import notify
from app.services.unsubscribe import unsubscribe_url as unsub_url

log = logging.getLogger(__name__)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_LABEL = {"nda": "NDA", "msa": "MSA", "sow": "SOW"}

# Signed paperwork can take weeks to come back through a vendor's legal team,
# so this follows the portal's 21-day window rather than the 7-day default. A
# link that dies first just means the recruiter resends.
AGREEMENT_TTL_DAYS = 21


def send_agreement(
    db: Session, *, vendor: Company, kind: str, actor: User,
    to_email: Optional[str] = None, note: Optional[str] = None,
) -> dict:
    """Generate the agreement from the template and email it to the vendor.

    `note` is why we are asking again — "the copy you sent was the unsigned
    original". Without it a vendor who already replied gets what looks like
    the same email twice and has no idea what went wrong.
    """
    if kind not in TEMPLATE_KINDS:
        raise ValueError(f"Unknown agreement: {kind}")
    recipient = (to_email or vendor.spoc_email or "").strip()
    if not recipient:
        raise ValueError("This vendor has no contact email")

    # Their own template if they have one, else the standard.
    context = agr.vendor_context(vendor)
    blob, tpl = agr.render(db, kind, context, vendor_id=vendor.id)

    # The token names the vendor and the kind; whoever holds it may return a
    # signed copy for that one agreement and nothing else.
    reply_to = mint(
        db, purpose="agreement",
        entity_type="company", entity_id=vendor.id,
        actor_id=actor.id,
        context={"kind": kind, "template_id": tpl.id},
        ttl_days=AGREEMENT_TTL_DAYS,
    )

    label = _LABEL[kind]
    filename = f"{label} - {vendor.name}.docx"
    html, text = render_notification(
        heading=(f"{label} — please send the signed copy" if note
                 else f"{label} for signature"),
        lead=(
            f"Attached is our {label} for {vendor.name}. Please sign it and "
            "reply to this email with the signed copy attached — it files "
            "itself against your record, so there is nothing else to do."
        ),
        # The reason sits in its own quoted block rather than inside the
        # prose, so it reads as a message from a person.
        note=note or None,
        note_label="Why we're asking again" if note else "Note",
        recipient_name=vendor.spoc_name,
        tone="info",
        badge="📄",
        kind_label="Agreement",
        # A vendor has no account and no notification settings — the same
        # reasoning as the requirement share, which this had not followed:
        # the footer was telling vendors they were receiving it "because of
        # your notification settings" (Satish, 2026-08-29).
        audience="vendor",
        sender_name=actor.name if actor else None,
        sender_email=reply_to,
        unsubscribe_url=unsub_url(recipient),
        # Replying IS the mechanism here, so it gets the dedicated slot
        # rather than being buried in the prose above.
        reply_hint="Reply to this email with the signed copy attached.",
        preheader=f"{label} for signature — sign and reply with the signed copy",
    )
    # Store the file FIRST, and refuse to proceed without it. The email used
    # to go out before anything was persisted, so an S3 failure produced a
    # vendor holding a signable NDA the CRM had no record of sending — and a
    # crash mid-request did the same. Now nothing reaches the vendor unless
    # everything about the send committed.
    now = datetime.now(timezone.utc)
    key = s3svc.make_key("company", vendor.id, filename)
    try:
        s3svc.put_object_bytes(key, blob)
    except Exception:
        log.exception("could not store the outgoing %s for %s", kind, vendor.id)
        raise ValueError("Could not store the document — nothing was sent. Try again.")

    # Through the outbox rather than send_email: the drain applies the
    # suppression list (an unsubscribed vendor stays unsubscribed), the
    # EMAIL_ALLOWLIST guard (a dev pointed at prod cannot mail a real vendor),
    # the List-Unsubscribe header, and retries. The old reason for sending
    # directly — "the outbox has nowhere to put a file" — stopped being true
    # when queue_email grew attachments. Delivery moves by up to a minute,
    # on a document that takes weeks to come back.
    # The Document's id is minted here so the outbox row can carry it in its
    # dedupe_key. That link is what lets the daily reconciliation notice a
    # send that terminally failed at the drain — suppressed, or undeliverable
    # after retries — and say so, instead of the record forever claiming
    # "sent" and the day-7 reminder chasing the vendor for an email they
    # never received.
    doc_id = str(uuid.uuid4())
    queue_email(
        db,
        kind="vendor_agreement_send",
        to_email=recipient,
        subject=f"{label} for signature — {vendor.name}",
        html=html, text=text,
        reply_to=reply_to,
        audience="vendor",
        entity_type="company", entity_id=vendor.id,
        attachments=[{"name": filename, "s3_key": key, "content_type": DOCX_MIME}],
        dedupe_key=f"agreement-send:{doc_id}",
    )

    # MAX, not COUNT: same reasoning as the inbound path — counting over
    # soft-deleted rows reuses a version number after a delete.
    prior = (
        db.query(func.max(Document.version))
        .filter(
            Document.entity_type == "company", Document.entity_id == vendor.id,
            Document.doc_type == kind,
        )
        .scalar()
    ) or 0
    db.add(Document(
        id=doc_id,
        entity_type="company", entity_id=vendor.id,
        name=filename, s3_key=key, content_type=DOCX_MIME,
        size_bytes=len(blob), doc_type=kind, version=prior + 1,
        status="sent", sent_at=now, uploaded_by=actor.id,
    ))
    log_activity(
        db, entity_type="company", entity_id=vendor.id,
        action=f"{kind}_sent", actor_id=actor.id,
        payload={"to": recipient, "template_id": tpl.id},
    )
    # One transaction: token, file record, activity and the email row land
    # together or not at all.
    db.commit()
    log.info("%s queued to %s for vendor %s", label, recipient, vendor.id)
    return {"sent_to": recipient, "kind": kind, "template": tpl.name}


def _alert_inbound_problem(
    db: Session, *, vendor: Company, kind: str, actor_id, title: str, detail: str
) -> None:
    """Tell a human that a vendor's reply did not land as an agreement.

    Every branch that returns "skipped" is a case where the VENDOR believes
    they are finished. Logging it and moving on leaves both sides thinking the
    other has it.
    """
    targets = [actor_id] if actor_id else []
    if actor_id:
        mgr = (
            db.query(User.manager_id, User.secondary_manager_id)
            .filter(User.id == actor_id)
            .first()
        )
        if mgr:
            targets += [m for m in mgr if m]
    targets = [
        u.id for u in db.query(User.id)
        .filter(User.id.in_([t for t in targets if t]), User.active.is_(True))
        .all()
    ] if targets else []
    try:
        notify(
            db, user_ids=targets, actor_id=None,
            kind="vendor_agreement_problem",
            title=title, body=detail,
            entity_type="company", entity_id=vendor.id,
            also_email=True, email_link_path="/admin/vendors",
            party_targets={"recruiter": targets},
            email_context={"vendor_name": vendor.name, "agreement": _LABEL[kind]},
            email_note=detail, email_note_label="What happened",
            # One per vendor+kind per day: a vendor mailing back and forth on
            # one thread should not mail the recruiter each time.
            email_dedupe_key=f"agreement-problem:{vendor.id}:{kind}",
            # The email key covers the mail; this covers the bell, so a vendor
            # mailing back and forth on one thread leaves one item, not five.
            in_app_dedupe_window_hours=24,
        )
        db.commit()
    except Exception:
        log.exception("could not raise the inbound problem alert for %s", vendor.id)


def _agreement_rank(filename: str, kind: str) -> int:
    """How likely this attachment is the signed agreement itself.

    Filename is all we have — nothing reads inside the document. It is a
    heuristic, so it only ever picks WHICH attachment is the agreement; every
    attachment is still kept.
    """
    n = filename.lower()
    score = 0
    if kind in n or _LABEL[kind].lower() in n:
        score += 4
    if "sign" in n or "executed" in n:
        score += 2
    # The things vendors send alongside, which are not the agreement.
    if any(w in n for w in ("gst", "cheque", "check", "pan", "invoice", "msme", "cin")):
        score -= 4
    return score


@register("agreement")
def handle_signed_agreement(db: Session, row, body: str, msg) -> dict:
    """File a signed agreement that arrived as a reply attachment."""
    from app.services.vendor_inbound import _attachments

    ctx_kind = None
    try:
        import json

        ctx_kind = (json.loads(row.context or "{}") or {}).get("kind")
    except Exception:
        log.warning("agreement token %s has unreadable context", row.id)
    if ctx_kind not in TEMPLATE_KINDS:
        return {"status": "skipped", "reason": "unknown_kind"}

    vendor = (
        db.query(Company)
        .filter(Company.id == row.entity_id, Company.deleted_at.is_(None))
        .first()
    )
    if not vendor:
        return {"status": "skipped", "reason": "vendor_gone"}

    # Only a document is meaningful here. A vendor replying "we'll sign next
    # week" is a real message, but it is not a signed agreement — filing it as
    # one would clear a warning that should still be showing.
    files = list(_attachments(msg, (".pdf", ".doc", ".docx")))
    if not files:
        log.info("agreement reply for %s carried no document", vendor.id)
        # Not an agreement, but a real message from a real vendor — "who do we
        # address clause 4 to?" deserves an answer, not a log line. Also
        # catches a scan sent as .jpg or .heic, which _attachments filters out.
        _alert_inbound_problem(
            db, vendor=vendor, kind=ctx_kind, actor_id=row.actor_id,
            title=f"{vendor.name} replied about their {_LABEL[ctx_kind]}",
            detail=(body[:280] if body else
                    "They replied without attaching a document we can read."),
        )
        return {"status": "skipped", "reason": "no_attachment"}

    # Vendors return the signed agreement alongside their onboarding bundle —
    # a GST certificate, a cancelled cheque. Filing every attachment as a
    # signed agreement made three rows claiming to be the same one, and the
    # reader takes the newest, which could be the cheque. Only the best match
    # is the agreement; the rest are filed as ordinary documents.
    files.sort(key=lambda f: _agreement_rank(f[0], ctx_kind), reverse=True)
    signed_name, signed_blob = files[0]
    extras = files[1:]

    now = datetime.now(timezone.utc)
    filed = 0
    for name, blob in [(signed_name, signed_blob)]:
        try:
            key = s3svc.make_key("company", vendor.id, name)
            s3svc.put_object_bytes(key, blob)
        except Exception:
            log.exception("could not store signed %s for %s", ctx_kind, vendor.id)
            continue
        # MAX, not COUNT: rows are soft-deleted, so counting reuses a version
        # number after a delete and two different documents end up claiming to
        # be the same version of the same agreement.
        prior = (
            db.query(func.max(Document.version))
            .filter(
                Document.entity_type == "company", Document.entity_id == vendor.id,
                Document.doc_type == ctx_kind,
            )
            .scalar()
        ) or 0
        db.add(Document(
            entity_type="company", entity_id=vendor.id,
            name=name, s3_key=key, size_bytes=len(blob),
            doc_type=ctx_kind, version=prior + 1,
            # NOT signed. Nothing here has looked inside the file, and a
            # vendor replying to the NDA thread with a signed MSA, or with
            # the unsigned original still attached, is ordinary behaviour.
            # signed_at is set on approval, by the person who checked it.
            status="pending_review", signed_at=None,
            content_type=DOCX_MIME if name.lower().endswith(".docx") else None,
            uploaded_by=None,  # arrived by email, not an authenticated upload
        ))
        filed += 1

    if not filed:
        # The vendor believes they have returned their signed agreement — they
        # replied where they were told to and got no bounce — and we have
        # nothing but a log line. Someone has to chase it by hand, so someone
        # has to be told.
        _alert_inbound_problem(
            db, vendor=vendor, kind=ctx_kind, actor_id=row.actor_id,
            title=f"Could not file {vendor.name}'s {_LABEL[ctx_kind]}",
            detail=(
                f"{vendor.name} replied with a document for their "
                f"{_LABEL[ctx_kind]} but it could not be stored. They think it "
                "is done. Ask them to send it again."
            ),
        )
        return {"status": "skipped", "reason": "storage_failed"}

    # Whatever else came with it — kept, but not as the agreement. doc_type is
    # left NULL rather than invented: the check constraint only permits the
    # known kinds, and a new one would need a migration for what is a filing
    # nicety. NULL means "a document on this vendor", which is what it is.
    for name, blob in extras:
        try:
            key = s3svc.make_key("company", vendor.id, name)
            s3svc.put_object_bytes(key, blob)
            db.add(Document(
                entity_type="company", entity_id=vendor.id,
                name=name, s3_key=key, size_bytes=len(blob),
                doc_type=None, version=1, status=None,
                uploaded_by=None,
            ))
        except Exception:
            log.exception("could not store extra attachment for %s", vendor.id)

    label = _LABEL[ctx_kind]
    # "received", not "signed" — nobody has confirmed it yet, and the activity
    # feed is where a paperwork dispute gets settled.
    log_activity(
        db, entity_type="company", entity_id=vendor.id,
        action=f"{ctx_kind}_received", actor_id=None,
        payload={"via": "email", "files": filed, "name": signed_name},
    )

    # Tell whoever sent it, plus their manager — the same audience the vendor
    # reply notifications use.
    targets = [row.actor_id] if row.actor_id else []
    if row.actor_id:
        mgr = (
            db.query(User.manager_id, User.secondary_manager_id)
            .filter(User.id == row.actor_id)
            .first()
        )
        if mgr:
            targets += [m for m in mgr if m]
    targets = [
        u.id for u in db.query(User.id)
        .filter(User.id.in_([t for t in targets if t]), User.active.is_(True))
        .all()
    ] if targets else []
    if targets:
        notify(
            db, user_ids=targets, actor_id=None,
            kind="vendor_agreement_received",
            title=f"{vendor.name} sent their {label} — please check it",
            body=(body[:280] if body else None),
            entity_type="company", entity_id=vendor.id,
            also_email=True,
            # Plain list: the vendors page has no drawer deep-link yet, and a
            # ?open= that nothing reads would just look broken.
            email_link_path="/admin/vendors",
            party_targets={"recruiter": targets},
            email_context={"vendor_name": vendor.name, "agreement": label},
            # A vendor forwarding their legal team's cover note, then the GST
            # bundle, fires this handler each time. One email per vendor+kind
            # per window, not one per reply.
            email_dedupe_key=f"agreement-received:{vendor.id}:{ctx_kind}",
            in_app_dedupe_window_hours=24,
            # A signed agreement is a BD event, not a personal one: it is the
            # moment a vendor becomes usable, and BD monitors that whether or
            # not the recruiter who sent it is around. The registry already
            # marks this kind bd_copy; suppressing it here was an oversight
            # (Satish, 2026-08-29 — the signed notice reached only the sender).
        )
    db.commit()
    log.info("signed %s filed for vendor %s (%s file(s))", label, vendor.id, filed)
    return {"status": "filed", "kind": ctx_kind, "vendor_id": vendor.id, "files": filed}
