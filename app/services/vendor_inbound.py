"""Vendor replies arriving by email (Phase 3).

Vendors will not all use the portal. Some hit reply and attach three resumes,
some reply "we have 2 profiles, what's the budget?", some forward the thread to
a colleague. This reads the raw mail SES drops in S3 and files each one against
the right requirement.

Routing is deterministic, not fuzzy: the recipient address carries the share's
token (`jd-{token}@reply.example.com`), so we know exactly which vendor
and which requirement without guessing from the sender. That matters because
the existing Gmail sync matches senders against `primary_email` only and would
never recognise a vendor's SPOC.

What we deliberately DON'T do:
 - No parsing of the body for candidate names. A human reads prose; a parser
   guesses wrong and files rubbish against a real requirement.
 - No auto-creating profiles from attachments alone. An attachment becomes a
   candidate with the filename as its name and the recruiter confirms — the
   analyser already handles "resume in, structured profile out" far better.

We DO read the resume attachment's text layer for name/email/phone (not the
email body — that rule stands). Without it these candidates carried no contact
details at all and could never be matched against a profile another vendor had
already sent, which is the whole point of duplicate detection.
"""
import hashlib
import email
import logging
import re
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.message import Message
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.candidate import Candidate
from app.models.document import Document
from app.models.jd import JDAssignment, JobDescription
from app.models.vendor_share import JDVendorShare
from app.services import s3 as s3svc
from app.services.activity import log as log_activity
from app.services.vendor_notify import notify_vendor_reply
from app.services.vendor_reply_tokens import hash_token, is_expired
from app.services.resume_contact import parse_contact_bytes
from app.services.candidate_duplicates import find_duplicates

log = logging.getLogger(__name__)

# jd-{token}@reply.example.com — the only address shape we route on.
_TOKEN_RE = re.compile(r"jd-([a-z0-9]{6,32})@", re.I)

# SES scans every inbound message (ScanEnabled on the receipt rule) and writes
# its verdicts into these headers. We were not reading them at all: a spam or
# virus-flagged message was filed against a real requirement exactly like a
# clean one. FAIL means the check ran and the message failed it; GRAY/PROCESSING
# FAILED mean SES could not decide, which is not grounds to discard a genuine
# vendor reply.
_VERDICT_HEADERS = (
    "X-SES-Spam-Verdict",
    "X-SES-Virus-Verdict",
)


def _flagged(msg: Message) -> Optional[str]:
    """The name of the first verdict that came back FAIL, or None."""
    for h in _VERDICT_HEADERS:
        if (_decode(msg.get(h)) or "").strip().upper() == "FAIL":
            return h
    return None


_RESUME_EXT = (".pdf", ".doc", ".docx", ".rtf")
_MAX_ATTACH_MB = 15


def _decode(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _find_token(msg: Message) -> Optional[str]:
    """Look across every recipient header — vendors reply-all, forward, and cc
    colleagues, so the token can arrive in any of them."""
    for header in ("To", "Delivered-To", "X-Original-To", "Cc", "X-Forwarded-To"):
        for raw in msg.get_all(header, []):
            m = _TOKEN_RE.search(_decode(raw))
            if m:
                return m.group(1).lower()
    return None


def _body_text(msg: Message) -> str:
    """The reply text, with the quoted history trimmed. We keep it as a note for
    a human — we never parse it for data."""
    part_text = ""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(
                part.get("Content-Disposition") or ""
            ):
                try:
                    part_text = part.get_payload(decode=True).decode(
                        part.get_content_charset() or "utf-8", errors="replace"
                    )
                    break
                except Exception:
                    continue
    else:
        try:
            part_text = (msg.get_payload(decode=True) or b"").decode(
                msg.get_content_charset() or "utf-8", errors="replace"
            )
        except Exception:
            part_text = ""

    lines: list[str] = []
    for line in part_text.splitlines():
        s = line.strip()
        # Stop at the quoted original — everything below is our own email.
        if s.startswith(">") or re.match(r"^On .+ wrote:$", s) or s.startswith("-----Original Message"):
            break
        lines.append(line)
    return "\n".join(lines).strip()[:4000]


def _attachments(
    msg: Message, allowed_ext: tuple[str, ...] = _RESUME_EXT
) -> Iterable[tuple[str, bytes]]:
    """Attachments worth keeping. `allowed_ext` defaults to resumes for the
    vendor path; a comment reply passes a wider list."""
    for part in msg.walk():
        disp = str(part.get("Content-Disposition") or "")
        if "attachment" not in disp:
            continue
        name = _decode(part.get_filename() or "")
        if not name.lower().endswith(allowed_ext):
            continue
        try:
            data = part.get_payload(decode=True) or b""
        except Exception:
            continue
        if not data or len(data) > _MAX_ATTACH_MB * 1024 * 1024:
            continue
        yield name, data


def has_any_attachment(msg: Message) -> bool:
    """Whether the message carries any attachment at all.

    Deliberately broader than `_attachments`: this only answers "is there
    something here worth looking at?", so a reply that carries a scan as a
    .jpg or an unrecognised type still reaches its handler and gets a proper
    reason rather than being dropped as an empty auto-responder.
    """
    for part in msg.walk():
        if "attachment" in str(part.get("Content-Disposition") or ""):
            return True
    return False


def _clean_candidate_name(filename: str) -> str:
    """The filename is the only name we have. Same cleanup the analyser uses —
    a recruiter can correct it, but "Naukri_Priya_Sharma(1).pdf" shouldn't
    become a candidate called that."""
    stem = re.sub(r"\.[a-z0-9]{2,5}$", "", filename, flags=re.I)
    stem = re.sub(r"^naukri[_-]", "", stem, flags=re.I)
    stem = re.sub(r"\s*\(\d+\)\s*$", "", stem)
    stem = re.sub(r"[_]+", " ", stem)
    stem = re.sub(r"\s*(resume|cv|profile)\s*$", "", stem, flags=re.I)
    return " ".join(stem.split()).strip() or "Unnamed profile"


def process_message(db: Session, raw: bytes, s3_key: str) -> dict:
    """File one inbound email. Returns a small dict for the task log."""
    msg = email.message_from_bytes(raw)
    flagged = _flagged(msg)
    if flagged:
        # Quarantine by refusing to act. The object is still deleted by the
        # caller; we simply never touch a requirement with it.
        log.warning("inbound mail rejected by %s: s3_key=%s", flagged, s3_key)
        return {"status": "rejected", "reason": flagged, "s3_key": s3_key}

    token = _find_token(msg)
    if not token:
        # Mail to the reply domain that isn't a share reply — a bounce, an
        # auto-responder, or someone guessing. Nothing to do.
        return {"status": "no_token", "s3_key": s3_key}

    share = (
        db.query(JDVendorShare)
        .filter(
            JDVendorShare.reply_token_hash == hash_token(token),
            JDVendorShare.deleted_at.is_(None),
        )
        .first()
    )
    if not share:
        return {"status": "unknown_token", "s3_key": s3_key}

    jd = db.query(JobDescription).filter(JobDescription.id == share.jd_id).first()
    if not jd or jd.deleted_at is not None:
        return {"status": "jd_gone", "share_id": share.id}

    subject = _decode(msg.get("Subject"))
    body = _body_text(msg)
    files = list(_attachments(msg))

    # An expired link should not silently swallow a reply — the vendor did the
    # right thing, our clock ran out. File it and tell the recruiter.
    expired = is_expired(share.reply_expires_at)

    created = 0
    for filename, data in files:
        try:
            key = s3svc.make_key("vendor-submission", share.id, filename)
            s3svc.put_object_bytes(key, data)
            # Contact details from the resume's text layer, so this profile is
            # visible to duplicate detection. Falls back to the filename when
            # there's no text (a scanned PDF), exactly as before.
            parsed = parse_contact_bytes(data, filename)
            cand = Candidate(
                full_name=parsed.name or _clean_candidate_name(filename),
                primary_email=parsed.email,
                primary_phone=parsed.phone,
                candidate_type="V",
                vendor_company_id=share.vendor_company_id,
                source="vendor_email",
            )
            db.add(cand)
            db.flush()

            # Same person, already sent by someone else? Note it on the profile
            # so the recruiter sees it without running a check by hand.
            dup_note = ""
            try:
                dupes = find_duplicates(
                    db, email=parsed.email, phone=parsed.phone, name=cand.full_name,
                    resume_sha256=hashlib.sha256(data).hexdigest(),
                    exclude_candidate_id=cand.id, limit=3,
                )
                strong = [d for d in dupes if d.tier == "strong"]
                if strong:
                    dup_note = " · possible duplicate of " + ", ".join(
                        d.candidate_name or d.candidate_id[:8] for d in strong
                    )
            except Exception:
                log.exception("vendor inbound: duplicate check failed")
            doc = Document(
                entity_type="candidate", entity_id=cand.id,
                name=filename, s3_key=key,
                # Bytes are already in hand here — hashing is free and makes
                # these otherwise-blind profiles matchable.
                content_sha256=hashlib.sha256(data).hexdigest(),
            )
            db.add(doc)
            db.flush()
            cand.resume_document_id = doc.id
            db.add(JDAssignment(
                jd_id=jd.id, candidate_id=cand.id, status="submitted",
                notes=f"Emailed by {share.contact_name or share.contact_email}"
                      + (f" · {subject}" if subject else "")
                      + dup_note,
                # No quoted rate here — an emailed resume carries no structured
                # figure, and guessing one from prose would be worse than none.
                vendor_share_id=share.id,
                submitted_by_id=share.sent_by_id,
            ))
            created += 1
        except Exception:
            log.exception("vendor inbound: attachment %s failed", filename)

    # The reply text is always kept, attachments or not — "what's the budget?"
    # needs a person, and losing it would be worse than any parsing error.
    if body:
        stamp = datetime.now(timezone.utc).strftime("%b %d")
        entry = f"[{stamp}] {body}"
        share.response_note = f"{(share.response_note or '').strip()}\n\n{entry}".strip()

    if created:
        share.profiles_received = (share.profiles_received or 0) + created
    share.status = "responded"
    share.responded_at = datetime.now(timezone.utc)
    jd.updated_at = datetime.now(timezone.utc)

    log_activity(
        db, entity_type="job_description", entity_id=jd.id,
        action="vendor_replied_email", actor_id=None,
        payload={"vendor_share_id": share.id, "profiles": created,
                 "had_text": bool(body), "expired_link": expired,
                 "contact": share.contact_email},
    )

    # The whole requirement team, not just whoever floated it (Satish,
    # 2026-08-28) — and on a vendor kind, so it can be tuned in Notification
    # Studio separately from ordinary submissions.
    notify_vendor_reply(
        db, share=share, jd=jd, profiles=created, message_text=body,
    )

    db.commit()
    return {"status": "filed", "share_id": share.id, "profiles": created,
            "text": bool(body), "expired_link": expired}


def route_message(db: Session, raw: bytes, s3_key: str) -> dict:
    """Send a message to the handler its recipient address names.

    Vendor replies (`jd-`) keep their existing path untouched. Everything else
    is looked up in the inbound handler registry, which purposes register
    themselves with — so adding a reply type never means editing this poller.
    """
    from app.services.inbound_router import handle as route_generic

    handled = route_generic(db, raw, s3_key)
    if handled is not None:
        return handled
    return process_message(db, raw, s3_key)


def poll_inbound(db: Session, limit: int = 25) -> dict:
    """Drain the SES drop bucket. Each message is deleted once filed, so the
    bucket is the queue and nothing is processed twice."""
    settings = get_settings()
    bucket, prefix = settings.inbound_mail_bucket, settings.inbound_mail_prefix
    client = s3svc._client()  # same region as the rest of the app now
    # Deliberately NOT caught: a poller that cannot read the bucket must fail
    # loudly. Swallowing this returned {"listed": 0} on every run, so a missing
    # IAM permission looked exactly like an empty inbox — vendor replies would
    # have piled up in S3 with every health signal green (2026-08-28).
    listing = client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=limit)

    filed = skipped = rejected = unroutable = 0
    for obj in listing.get("Contents", []):
        key = obj["Key"]
        if key.endswith("/") or key.endswith("AMAZON_SES_SETUP_NOTIFICATION"):
            continue
        try:
            raw = client.get_object(Bucket=bucket, Key=key)["Body"].read()
            # Dispatch on the address prefix. `jd-` stays on this module's own
            # path; anything else goes to the generic handler registry.
            result = route_message(db, raw, key)
            status = result.get("status")
            if status == "filed":
                filed += 1
            elif status == "rejected":
                rejected += 1
            elif status == "no_token":
                # Counted and logged, not silently eaten. With one prefix this
                # was harmless; with several, a routing bug looks exactly like
                # an empty inbox unless someone can see this number.
                unroutable += 1
                log.info("inbound mail with no recognised token: s3_key=%s", key)
            else:
                skipped += 1
            # Delete either way: an unroutable message re-read every minute
            # would loop forever. The 90-day lifecycle keeps nothing anyway.
            client.delete_object(Bucket=bucket, Key=key)
        except Exception:
            db.rollback()
            log.exception("vendor inbound: processing %s failed", key)
    out = {
        "listed": len(listing.get("Contents", [])), "filed": filed,
        "skipped": skipped, "rejected": rejected, "unroutable": unroutable,
    }
    if rejected or unroutable:
        log.warning("inbound poll: %s rejected, %s unroutable", rejected, unroutable)
    return out
