"""Vendor portal — public, no login (Phase 2).

Access model, copied from screening_public because it has already been reasoned
through:
 - Every call carries the share's reply token; we hash it and match the live
   row, so a resend invalidates the old link immediately.
 - Expiry is re-checked against the row on every call, not trusted from the
   token (the token carries no claims — it has to fit in an email local part).
 - GET reads, POST mutates. Mail scanners prefetch links, so opening one must
   never change anything except the "viewed" stamp, which is idempotent.
 - Blast radius: a token can only read ITS OWN share and add profiles to ITS
   OWN requirement. It cannot list requirements, see other vendors' rates, see
   our internal budget, or read anything about other submissions.

What the vendor sees is the SNAPSHOT they were sent (sent_title/description/
monthly_rate), never the live requirement — the recruiter may have edited it
since, and rewriting history under them would be dishonest.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.candidate import Candidate
from app.models.company import Company
from app.models.jd import JobDescription, JDAssignment
from app.models.activity import Activity
from app.models.user import User
from app.models.vendor_share import JDVendorShare
from app.services import s3 as s3svc
from app.services.activity import log as log_activity
from app.services.notifications import notify
from app.services.vendor_notify import notify_vendor_reply
from app.services.vendor_reply_tokens import hash_token, is_expired

log = logging.getLogger(__name__)

router = APIRouter(prefix="/vendor-portal", tags=["Vendor portal (public)"])

_MAX_PROFILES_PER_SUBMIT = 20
_ALLOWED_RESUME = {
    "application/pdf": ".pdf",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}


def _load_share(db: Session, token: str) -> JDVendorShare:
    """Resolve a token to its share, or refuse. Every failure mode returns the
    same shape so the endpoint can't be used to probe which tokens exist."""
    if not token or len(token) > 64:
        raise HTTPException(status_code=404, detail="This link is not valid.")
    share = (
        db.query(JDVendorShare)
        .filter(
            JDVendorShare.reply_token_hash == hash_token(token),
            JDVendorShare.deleted_at.is_(None),
        )
        .first()
    )
    if not share:
        raise HTTPException(status_code=404, detail="This link is not valid.")
    if is_expired(share.reply_expires_at):
        raise HTTPException(status_code=410, detail=_expired_payload(db, share))
    return share


def _expired_payload(db: Session, share: JDVendorShare) -> dict:
    """Who to contact, and the offer to request a fresh link — an expired link
    with no way forward just sends the vendor back to email."""
    sender = (
        db.query(User).filter(User.id == share.sent_by_id).first()
        if share.sent_by_id else None
    )
    return {
        "code": "link_expired",
        "message": "This link has expired.",
        "requirement": share.sent_title,
        "contact_name": sender.name if sender else None,
        "contact_email": sender.email if sender else None,
        "can_request_new": True,
    }


class PortalProfileIn(BaseModel):
    full_name: str = Field(min_length=1, max_length=200)
    email: Optional[str] = Field(default=None, max_length=200)
    phone: Optional[str] = Field(default=None, max_length=40)
    # What the vendor is asking for this candidate. Compared against the rate
    # we showed them, so a recruiter can see who is quoting above it.
    quoted_monthly_rate: Optional[float] = None
    notes: Optional[str] = Field(default=None, max_length=2000)
    # Set when the vendor uploaded a CV via the presign step.
    cv_s3_key: Optional[str] = None
    cv_filename: Optional[str] = None


class PortalSubmit(BaseModel):
    profiles: List[PortalProfileIn] = []
    message: Optional[str] = Field(default=None, max_length=2000)


class PortalView(BaseModel):
    """Only what a vendor is allowed to see. No budget, no other vendors, no
    other submissions, no client name beyond what the recruiter typed."""
    vendor_name: Optional[str] = None
    contact_name: Optional[str] = None
    title: str
    description: Optional[str] = None
    monthly_rate: Optional[float] = None
    rate_currency: Optional[str] = None
    status: str
    profiles_submitted: int = 0
    expires_at: Optional[datetime] = None


@router.get("", response_model=PortalView)
def view_share(
    t: str = Query(..., description="Share token from the email"),
    db: Session = Depends(get_db),
):
    share = _load_share(db, t)
    # Opening the link is the only thing a GET may change, and it is
    # idempotent — a mail scanner prefetching it costs nothing.
    if share.status == "sent":
        share.status = "viewed"
        share.viewed_at = datetime.now(timezone.utc)
        db.commit()
    vendor_name = db.query(Company.name).filter(Company.id == share.vendor_company_id).scalar()
    return PortalView(
        vendor_name=vendor_name,
        contact_name=share.contact_name,
        title=share.sent_title,
        description=share.sent_description,
        monthly_rate=share.monthly_rate,
        rate_currency=share.rate_currency,
        status=share.status,
        profiles_submitted=share.profiles_received or 0,
        expires_at=share.reply_expires_at,
    )


@router.post("/upload-url")
def presign_resume(
    t: str = Query(...),
    filename: str = Query(..., max_length=255),
    content_type: str = Query(..., max_length=120),
    db: Session = Depends(get_db),
):
    """A presigned PUT so the browser uploads straight to S3. Token-gated and
    MIME-restricted — the same shape as the screener's media upload."""
    share = _load_share(db, t)
    if content_type not in _ALLOWED_RESUME:
        raise HTTPException(status_code=400, detail="Please upload a PDF or Word document.")
    # Namespaced by share so a stray key can't be guessed into another vendor's
    # upload space.
    key = s3svc.make_key("vendor-submission", share.id, filename)
    signed = s3svc.presign_put(key, content_type)
    return {**signed, "s3_key": key, "filename": filename}


@router.post("/request-link")
def request_new_link(
    t: str = Query(...),
    db: Session = Depends(get_db),
):
    """An expired-link holder asks for a fresh one. This does NOT mint a token —
    it notifies the recruiter, who resends. Anything else would let an expired
    token renew itself, which defeats expiry entirely."""
    if not t or len(t) > 64:
        raise HTTPException(status_code=404, detail="This link is not valid.")
    share = (
        db.query(JDVendorShare)
        .filter(
            JDVendorShare.reply_token_hash == hash_token(t),
            JDVendorShare.deleted_at.is_(None),
        )
        .first()
    )
    if not share:
        raise HTTPException(status_code=404, detail="This link is not valid.")
    if not share.sent_by_id:
        raise HTTPException(status_code=400, detail="We can't reach the recruiter for this requirement.")
    # One request per hour per share — a vendor refreshing the page shouldn't
    # bombard the recruiter.
    recent = (
        db.query(Activity)
        .filter(
            Activity.entity_type == "job_description",
            Activity.entity_id == share.jd_id,
            Activity.action == "vendor_link_requested",
            Activity.created_at >= datetime.now(timezone.utc) - timedelta(hours=1),
        )
        .first()
    )
    if not recent:
        notify(
            db, user_ids=[share.sent_by_id], actor_id=None,
            kind="jd_status_changed",
            title=f"{share.contact_name or share.contact_email} needs a new link for {share.sent_title}",
            body="Their portal link expired. Open the requirement and hit Resend on their row.",
            entity_type="job_description", entity_id=share.jd_id,
            also_email=True, email_link_path=f"/admin/jds?id={share.jd_id}",
        )
        log_activity(
            db, entity_type="job_description", entity_id=share.jd_id,
            action="vendor_link_requested", actor_id=None,
            payload={"vendor_share_id": share.id, "contact": share.contact_email},
        )
        db.commit()
    return {"ok": True}


@router.post("/submit", response_model=PortalView)
def submit_profiles(
    body: PortalSubmit,
    t: str = Query(...),
    db: Session = Depends(get_db),
):
    """Profiles land as In-process on the requirement, attributed to the vendor
    and carrying their quoted rate — the same Profiles block recruiters already
    use, so vendor submissions are not a separate world."""
    share = _load_share(db, t)
    if not body.profiles and not (body.message or "").strip():
        raise HTTPException(status_code=400, detail="Add at least one profile, or a message.")
    if len(body.profiles) > _MAX_PROFILES_PER_SUBMIT:
        raise HTTPException(
            status_code=400,
            detail=f"Please submit at most {_MAX_PROFILES_PER_SUBMIT} profiles at a time.",
        )

    jd = db.query(JobDescription).filter(JobDescription.id == share.jd_id).first()
    if not jd or jd.deleted_at is not None:
        raise HTTPException(status_code=410, detail="This requirement is no longer open.")

    created = 0
    for p in body.profiles:
        name = p.full_name.strip()
        if not name:
            continue
        # Dedupe on email within this vendor, so a re-submission updates rather
        # than duplicating. No cross-vendor matching: two vendors sending the
        # same person is a real situation the recruiter must see.
        cand = None
        if p.email:
            cand = (
                db.query(Candidate)
                .filter(
                    Candidate.primary_email.ilike(p.email.strip()),
                    Candidate.vendor_company_id == share.vendor_company_id,
                    Candidate.deleted_at.is_(None),
                )
                .first()
            )
        if not cand:
            cand = Candidate(
                full_name=name,
                primary_email=(p.email or "").strip() or None,
                primary_phone=(p.phone or "").strip() or None,
                candidate_type="V",
                vendor_company_id=share.vendor_company_id,
                source="vendor_portal",
            )
            db.add(cand)
            db.flush()
        else:
            # Backfill blanks only — never overwrite what a human curated.
            if not cand.primary_phone and p.phone:
                cand.primary_phone = p.phone.strip()

        if p.cv_s3_key:
            try:
                from app.models.document import Document
                from app.services.candidate_duplicates import sha256_of_s3_object
                doc = Document(
                    entity_type="candidate", entity_id=cand.id,
                    name=p.cv_filename or "resume.pdf",
                    s3_key=p.cv_s3_key,
                    uploaded_by=None,  # an outsider, by design
                    content_sha256=sha256_of_s3_object(p.cv_s3_key),
                )
                db.add(doc)
                db.flush()
                cand.resume_document_id = doc.id
            except Exception:
                log.exception("vendor portal: attaching resume failed")

        existing = (
            db.query(JDAssignment)
            .filter(
                JDAssignment.jd_id == jd.id,
                JDAssignment.candidate_id == cand.id,
                JDAssignment.deleted_at.is_(None),
            )
            .first()
        )
        if existing:
            continue
        note_bits = [f"Via {share.contact_name or 'vendor'}"]
        if p.quoted_monthly_rate is not None:
            cur = share.rate_currency or "INR"
            note_bits.append(f"quoted {cur} {p.quoted_monthly_rate:,.0f}/month")
        if p.notes:
            note_bits.append(p.notes.strip())
        db.add(JDAssignment(
            jd_id=jd.id, candidate_id=cand.id, status="submitted",
            notes=" · ".join(note_bits),
            # Provenance as data: which float delivered this, and the rate as a
            # number so it can be compared against the requirement budget.
            vendor_share_id=share.id,
            quoted_monthly_rate=p.quoted_monthly_rate,
            quoted_currency=share.rate_currency,
            submitted_by_id=share.sent_by_id,  # the recruiter who floated it
        ))
        created += 1

    share.profiles_received = (share.profiles_received or 0) + created
    share.status = "responded"
    share.responded_at = datetime.now(timezone.utc)
    if body.message:
        prior = (share.response_note or "").strip()
        share.response_note = f"{prior}\n{body.message.strip()}".strip() if prior else body.message.strip()

    # Profiles arriving is work on the requirement (AUT-17).
    jd.updated_at = datetime.now(timezone.utc)
    log_activity(
        db, entity_type="job_description", entity_id=jd.id, action="vendor_submitted",
        actor_id=None,
        payload={"vendor_share_id": share.id, "profiles": created,
                 "contact": share.contact_email},
    )
    # A portal submission used to notify NOBODY — profiles arrived silently and
    # the team only found them by opening the requirement. Same helper and same
    # audience as an emailed reply: they are the same event.
    notify_vendor_reply(
        db, share=share, jd=jd, profiles=created,
        message_text=(body.message or None),
    )
    db.commit()

    vendor_name = db.query(Company.name).filter(Company.id == share.vendor_company_id).scalar()
    return PortalView(
        vendor_name=vendor_name, contact_name=share.contact_name,
        title=share.sent_title, description=share.sent_description,
        monthly_rate=share.monthly_rate, rate_currency=share.rate_currency,
        status=share.status, profiles_submitted=share.profiles_received or 0,
        expires_at=share.reply_expires_at,
    )
