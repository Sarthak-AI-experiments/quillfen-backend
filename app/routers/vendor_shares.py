"""Float a requirement out to vendors (Phase 1).

The recruiter picks vendors, edits what goes out, sets the monthly rate THAT
vendor sees, previews the real email, and sends. Each send stores a snapshot —
the JD can change afterwards without rewriting history, and different vendors
can legitimately be shown different rates.

Deliberately NOT a workflow engine: single level, no threading (Satish,
2026-08-28). Status is sent → viewed → responded, or declined.

Margin (budget − rate shown) is computed for internal callers only and never
appears in anything a vendor receives.
"""
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.config import get_settings
from app.database import get_db
from app.models.activity import Activity
from app.models.company import Company, CompanyContact
from app.models.document import Document
from app.services import s3 as s3svc
from app.models.jd import JobDescription, JDAssignment
from app.models.candidate import Candidate
from app.models.user import User
from app.models.vendor_share import JDVendorShare
from app.schemas.vendor_share import (
    VendorContactOut, VendorOption, VendorShareCreate, VendorShareListOut,
    VendorShareOut, VendorSharePreview, VendorSharePreviewOut,
    VendorShareStatusUpdate, VendorActivityRow,
    VendorScorecardRow, VendorScorecardOut,
    VendorShareDetail, VendorShareProfile,
    VendorOpenRequirement, VendorBulkShareCreate, VendorTimelineEvent,
    VendorAgreement, VendorAgreementsOut, VendorAgreementRegister,
    AgreementReject,
)
from app.routers.jds import _scope_jds
from app.services.activity import log as log_activity
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.notifications import notify
from app.services.unsubscribe import unsubscribe_url
from app.services.vendor_reply_tokens import make_reply_token
from app.services.vendor_privacy import scrub_client

router = APIRouter(prefix="/jds", tags=["vendor-shares"])

# NOTE: share-scoped routes are TWO segments (/vendor-shares/item/{id}) on
# purpose. A single-segment /jds/vendor-shares/{id} is shadowed by the JD
# router's /jds/{jd_id}, which registers first — the same trap the pipeline
# routes hit.

# Replies land here; the token in the local part says which share (see
# reply.example.com, SES inbound, set up 2026-08-28).
REPLY_DOMAIN = get_settings().inbound_reply_domain


def _jd_or_404(db: Session, jd_id: str) -> JobDescription:
    jd = db.query(JobDescription).filter(
        JobDescription.id == jd_id, JobDescription.deleted_at.is_(None)
    ).first()
    if not jd:
        raise HTTPException(status_code=404, detail="Requirement not found")
    return jd


def _money(amount: Optional[float], currency: Optional[str]) -> Optional[str]:
    if amount is None:
        return None
    cur = (currency or "INR").upper()
    symbol = {"INR": "₹", "USD": "$", "GBP": "£", "EUR": "€"}.get(cur, f"{cur} ")
    return f"{symbol}{amount:,.0f}/month"


def _share_out(db: Session, s: JDVendorShare) -> VendorShareOut:
    vendor = db.query(Company.name).filter(Company.id == s.vendor_company_id).scalar()
    sender = db.query(User.name).filter(User.id == s.sent_by_id).scalar() if s.sent_by_id else None
    return VendorShareOut(
        id=s.id, jd_id=s.jd_id, vendor_company_id=s.vendor_company_id,
        vendor_name=vendor, contact_email=s.contact_email, contact_name=s.contact_name,
        sent_title=s.sent_title, sent_description=s.sent_description,
        monthly_rate=s.monthly_rate, rate_currency=s.rate_currency,
        status=s.status, channel=s.channel,
        sent_by_id=s.sent_by_id, sent_by_name=sender,
        sent_at=s.sent_at, viewed_at=s.viewed_at, responded_at=s.responded_at,
        response_note=s.response_note, profiles_received=s.profiles_received or 0,
        reply_expires_at=s.reply_expires_at,
        created_at=s.created_at,
    )


def _client_name(db: Session, jd) -> Optional[str]:
    if not jd or not getattr(jd, "client_company_id", None):
        return None
    return db.query(Company.name).filter(Company.id == jd.client_company_id).scalar()


def _build_email(
    *, title: str, description: Optional[str], rate: Optional[float],
    currency: Optional[str], contact_name: Optional[str], reply_to: Optional[str],
    portal_url: Optional[str] = None,
    sender_name: Optional[str] = None, vendor_email: Optional[str] = None,
) -> tuple[str, str, str]:
    """The vendor-facing email. Only the shared rate appears — never the budget."""
    subject = f"Requirement: {title}"
    details: List[tuple[str, str]] = []
    money = _money(rate, currency)
    if money:
        details.append(("Rate", money))
    html, text = render_notification(
        heading=title,
        lead=(
            "We have an open requirement that may suit your bench. Send matching "
            "profiles using the button below, or just reply to this email."
        ),
        details=details or None,
        note=description or None,
        note_label="Requirement",
        recipient_name=contact_name,
        cta_url=portal_url,
        cta_label="Share profiles",
        tone="info",
        badge="📋",
        # A vendor has no account and no notification settings: the footer
        # names the recruiter who sent it instead (Satish, 2026-08-29).
        audience="vendor",
        sender_name=sender_name,
        sender_email=reply_to,
        unsubscribe_url=unsubscribe_url(vendor_email),
        preheader=f"Open requirement{f' · {money}' if money else ''} — share profiles or reply",
    )
    return subject, html, text


def _whatsapp_text(title: str, description: Optional[str], rate: Optional[float],
                   currency: Optional[str]) -> str:
    """Plain text for the wa.me share — the recruiter sends it themselves."""
    lines = [f"*{title}*"]
    money = _money(rate, currency)
    if money:
        lines.append(f"Rate: {money}")
    if description:
        body = description.strip()
        lines.append("")
        lines.append(body[:1200] + ("…" if len(body) > 1200 else ""))
    lines.append("")
    lines.append("Please share matching profiles. — Acme")
    return "\n".join(lines)


@router.get("/{jd_id}/vendor-options", response_model=List[VendorOption])
def vendor_options(
    jd_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    """Vendors the recruiter can float this requirement to, with their reachable
    addresses and how they have performed before."""
    _jd_or_404(db, jd_id)
    vendors = (
        db.query(Company)
        .filter(Company.company_type == "vendor", Company.deleted_at.is_(None))
        .order_by(Company.name)
        .all()
    )
    if not vendors:
        return []
    ids = [v.id for v in vendors]

    contacts = (
        db.query(CompanyContact)
        .filter(CompanyContact.company_id.in_(ids))
        .all()
    )
    by_company: dict[str, List[CompanyContact]] = {}
    for c in contacts:
        by_company.setdefault(c.company_id, []).append(c)

    # Lifetime activity + whether this requirement already went out to them.
    stats = dict(
        db.query(JDVendorShare.vendor_company_id, func.count(JDVendorShare.id))
        .filter(JDVendorShare.vendor_company_id.in_(ids), JDVendorShare.deleted_at.is_(None))
        .group_by(JDVendorShare.vendor_company_id).all()
    )
    profiles = dict(
        db.query(JDVendorShare.vendor_company_id, func.coalesce(func.sum(JDVendorShare.profiles_received), 0))
        .filter(JDVendorShare.vendor_company_id.in_(ids), JDVendorShare.deleted_at.is_(None))
        .group_by(JDVendorShare.vendor_company_id).all()
    )
    last = dict(
        db.query(JDVendorShare.vendor_company_id, func.max(JDVendorShare.sent_at))
        .filter(JDVendorShare.vendor_company_id.in_(ids), JDVendorShare.deleted_at.is_(None))
        .group_by(JDVendorShare.vendor_company_id).all()
    )
    on_this_jd = {
        r[0] for r in db.query(JDVendorShare.vendor_company_id)
        .filter(JDVendorShare.jd_id == jd_id, JDVendorShare.deleted_at.is_(None)).all()
    }

    out: List[VendorOption] = []
    for v in vendors:
        reachable: List[VendorContactOut] = []
        seen: set[str] = set()
        if v.spoc_email:
            reachable.append(VendorContactOut(email=v.spoc_email, name=v.spoc_name, label="SPOC"))
            seen.add(v.spoc_email.lower())
        # L1 first — the day-to-day contact.
        for c in sorted(by_company.get(v.id, []), key=lambda x: (x.level or "ZZ")):
            if not c.email or c.email.lower() in seen:
                continue
            reachable.append(VendorContactOut(
                email=c.email, name=c.name or c.full_name, label=c.level or "Contact",
            ))
            seen.add(c.email.lower())
        out.append(VendorOption(
            company_id=v.id, name=v.name, priority=v.priority,
            contacts=reachable,
            shares_sent=int(stats.get(v.id, 0) or 0),
            profiles_received=int(profiles.get(v.id, 0) or 0),
            last_shared_at=last.get(v.id),
            already_shared=v.id in on_this_jd,
        ))
    return out


@router.get("/vendor-activity/summary", response_model=List[VendorActivityRow])
def vendor_activity(
    db: Session = Depends(get_db),
    _: dict = Depends(require("jds", "view")),
):
    """Per-vendor float activity for the Vendors list — how many requirements
    each has been sent, how many responded, and when we last used them.

    Two segments on purpose (the JD router's /{jd_id} would shadow one)."""
    rows = (
        db.query(
            JDVendorShare.vendor_company_id,
            func.count(JDVendorShare.id),
            func.count(JDVendorShare.id).filter(JDVendorShare.status == "responded"),
            func.max(JDVendorShare.sent_at),
        )
        .filter(JDVendorShare.deleted_at.is_(None))
        .group_by(JDVendorShare.vendor_company_id)
        .all()
    )
    return [
        VendorActivityRow(
            vendor_company_id=vid, shares_sent=int(sent or 0),
            responded=int(resp or 0), last_shared_at=last,
        )
        for vid, sent, resp, last in rows
    ]


@router.get("/vendor-open-requirements/{vendor_id}", response_model=List[VendorOpenRequirement])
def vendor_open_requirements(
    vendor_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    """Open requirements this vendor could be sent — the vendor-side view of
    floating. Scoped like the requirements list, so a recruiter only offers
    what they can already see."""
    base = db.query(JobDescription).filter(
        JobDescription.deleted_at.is_(None),
        JobDescription.status == "open",
    )
    jds = _scope_jds(base, db, current["id"], "view").order_by(
        JobDescription.updated_at.desc()
    ).all()
    if not jds:
        return []

    jd_ids = [j.id for j in jds]
    shared = dict(
        db.query(JDVendorShare.jd_id, func.max(JDVendorShare.sent_at))
        .filter(
            JDVendorShare.vendor_company_id == vendor_id,
            JDVendorShare.jd_id.in_(jd_ids),
            JDVendorShare.deleted_at.is_(None),
        )
        .group_by(JDVendorShare.jd_id)
        .all()
    )
    filled = dict(
        db.query(JDAssignment.jd_id, func.count(JDAssignment.id))
        .filter(
            JDAssignment.jd_id.in_(jd_ids),
            JDAssignment.status == "placed",
            JDAssignment.deleted_at.is_(None),
        )
        .group_by(JDAssignment.jd_id)
        .all()
    )
    clients = dict(
        db.query(Company.id, Company.name)
        .filter(Company.id.in_([j.client_company_id for j in jds if j.client_company_id]))
        .all()
    ) if any(j.client_company_id for j in jds) else {}

    return [
        VendorOpenRequirement(
            jd_id=j.id, code=j.code, title=j.title,
            client_name=clients.get(j.client_company_id),
            location=j.location, priority=j.priority,
            positions=j.positions or 1, filled=int(filled.get(j.id, 0) or 0),
            budget_monthly=j.budget_monthly, budget_currency=j.budget_currency,
            description=j.description,
            already_shared=j.id in shared, last_shared_at=shared.get(j.id),
            updated_at=j.updated_at,
        )
        for j in jds
    ]


@router.post("/vendor-bulk-share/{vendor_id}", response_model=List[VendorShareOut])
def bulk_share_to_vendor(
    vendor_id: str,
    body: VendorBulkShareCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """Send several requirements to ONE vendor — the flow for "what have you
    got?" phone calls.

    Each requirement sends its own email with its own snapshot and rate. One
    combined email would force a single rate across different roles and make
    replies unroutable, since the token identifies exactly one share."""
    vendor = db.query(Company).filter(
        Company.id == vendor_id, Company.company_type == "vendor",
        Company.deleted_at.is_(None),
    ).first()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")
    if not body.items:
        raise HTTPException(status_code=400, detail="Pick at least one requirement")
    if not body.contact_email:
        raise HTTPException(status_code=400, detail="This vendor has no contact email")

    settings = get_settings()
    now = datetime.now(timezone.utc)
    created: List[JDVendorShare] = []

    for item in body.items:
        jd = db.query(JobDescription).filter(
            JobDescription.id == item.jd_id, JobDescription.deleted_at.is_(None)
        ).first()
        if not jd:
            continue
        token, token_hash, expires_at = make_reply_token()
        description = jd.description or ""
        if body.note:
            description = f"{body.note.strip()}\n\n{description}".strip()
        share = JDVendorShare(
            jd_id=jd.id, vendor_company_id=vendor.id,
            contact_email=body.contact_email, contact_name=body.contact_name,
            # Privacy: the title is the subject line — never the client's name.
            sent_title=scrub_client(jd.title, _client_name(db, jd)) or jd.title,
            sent_description=description or None,
            monthly_rate=item.monthly_rate,
            rate_currency=body.rate_currency or "INR",
            channel=body.channel or "email",
            status="sent", reply_token_hash=token_hash, reply_expires_at=expires_at,
            sent_by_id=current["id"], sent_at=now,
        )
        db.add(share)
        db.flush()

        if share.channel == "email":
            reply_to = f"jd-{token}@{REPLY_DOMAIN}"
            portal_url = f"{settings.frontend_url.rstrip('/')}/vendor-portal?t={token}"
            subject, html, text = _build_email(
                title=share.sent_title, description=share.sent_description,
                rate=share.monthly_rate, currency=share.rate_currency,
                contact_name=share.contact_name, reply_to=reply_to,
                portal_url=portal_url,
                sender_name=current.get("name"), vendor_email=share.contact_email,
            )
            queue_email(
                db, kind="vendor_requirement_share", to_email=share.contact_email,
                subject=subject, html=html, text=text, audience="vendor", from_name=f"{current.get('name') or 'Acme Software'} · Acme Software",
                entity_type="job_description", entity_id=jd.id,
                reply_to=reply_to, dedupe_key=f"vendor-share:{share.id}",
            )
        jd.updated_at = now  # floating is work on the requirement (AUT-17)
        log_activity(
            db, entity_type="job_description", entity_id=jd.id,
            action="floated_to_vendors", actor_id=current["id"],
            payload={"vendors": 1, "channel": body.channel, "via": "vendor_page",
                     "rate": item.monthly_rate},
        )
        created.append(share)

    if not created:
        raise HTTPException(status_code=400, detail="None of those requirements are still open")
    db.commit()
    return [_share_out(db, s) for s in created]




# ── Vendor agreements (NDA / MSA) ───────────────────────────────────────────
# Stored as Document rows with doc_type set, reusing the status/sent_at/
# signed_at columns the opportunity documents already use. No new table: an
# agreement IS a document, and giving it its own model would mean two places
# that store files.

AGREEMENT_KINDS = ("nda", "msa")
_AGREEMENT_LABEL = {"nda": "NDA", "msa": "MSA"}


def _vendor_or_404(db: Session, vendor_id: str) -> Company:
    """The vendor, or a 404. Checks company_type so a client company id can't
    be driven through the vendor agreement endpoints."""
    v = db.query(Company).filter(
        Company.id == vendor_id, Company.company_type == "vendor",
        Company.deleted_at.is_(None),
    ).first()
    if not v:
        raise HTTPException(status_code=404, detail="Vendor not found")
    return v


def _agreement_for(db: Session, vendor_id: str, kind: str) -> VendorAgreement:
    """The latest version of one agreement. Later uploads supersede earlier
    ones, so the newest row is the truth.

    A CONFIRMED agreement outranks a newer unconfirmed one. Without that, a
    vendor who replies again — a forward from their legal team, a duplicate —
    would put a pending row on top of a signed one, re-raise the warning and
    shut the SOW gate on a vendor whose paperwork is genuinely done.
    """
    d = (
        db.query(Document)
        .filter(
            Document.entity_type == "company",
            Document.entity_id == vendor_id,
            Document.doc_type == kind,
            Document.deleted_at.is_(None),
        )
        .order_by(
            Document.signed_at.desc().nullslast(),
            Document.created_at.desc(),
        )
        .first()
    )
    if not d:
        return VendorAgreement(kind=kind, status="missing")
    uploader = (
        db.query(User.name).filter(User.id == d.uploaded_by).scalar()
        if d.uploaded_by else None
    )
    # Something returned but not yet confirmed, shown even when a signed copy
    # already exists — otherwise a second reply would be invisible.
    pending = (
        db.query(Document)
        .filter(
            Document.entity_type == "company",
            Document.entity_id == vendor_id,
            Document.doc_type == kind,
            Document.status == "pending_review",
            Document.deleted_at.is_(None),
        )
        .order_by(Document.created_at.desc())
        .first()
    )

    return VendorAgreement(
        kind=kind,
        # signed_at is the fact that matters: a human confirmed this is the
        # signed agreement. A row with only sent_at is out with the vendor and
        # not yet back; one awaiting review is back but not yet confirmed.
        status=(
            "signed" if d.signed_at
            else "pending_review" if d.status == "pending_review"
            else "rejected" if d.status == "rejected"
            else "sent" if d.sent_at
            # Fail CLOSED. This used to fall back to "signed", so any row with
            # no signed_at and no status displayed as a signed agreement.
            else (d.status or "missing")
        ),
        document_id=d.id, name=d.name,
        sent_at=d.sent_at, signed_at=d.signed_at,
        uploaded_by_name=uploader,
        pending_document_id=pending.id if pending else None,
        pending_name=pending.name if pending else None,
        pending_received_at=pending.created_at if pending else None,
    )


@router.get("/vendor-agreements/{vendor_id}", response_model=VendorAgreementsOut)
def vendor_agreements(
    vendor_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """NDA and MSA status for a vendor, with the warnings the drawer shows."""
    vendor = db.query(Company).filter(
        Company.id == vendor_id, Company.company_type == "vendor",
        Company.deleted_at.is_(None),
    ).first()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")

    nda = _agreement_for(db, vendor_id, "nda")
    msa = _agreement_for(db, vendor_id, "msa")

    # Warnings are staged, not one blanket banner: an NDA gates sharing
    # requirements at all, an MSA gates the first placement. Telling someone
    # about the MSA before they have an NDA is noise.
    warnings: List[str] = []
    # A document waiting on US reads differently from one waiting on THEM —
    # the same warning would send someone chasing a vendor who already replied.
    if nda.status == "pending_review":
        warnings.append(
            "NDA returned and waiting to be checked — confirm it to clear this."
        )
    elif nda.status != "signed":
        warnings.append(
            "NDA not signed — get it signed before sharing requirements with this vendor."
        )
    elif msa.status == "pending_review":
        warnings.append(
            "MSA returned and waiting to be checked — confirm it before the first placement."
        )
    elif msa.status != "signed":
        warnings.append(
            "MSA not signed — it needs to be in place before the first placement."
        )
    return VendorAgreementsOut(nda=nda, msa=msa, warnings=warnings)


@router.post("/vendor-agreements/{vendor_id}", response_model=VendorAgreementsOut)
def register_vendor_agreement(
    vendor_id: str,
    body: VendorAgreementRegister,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Record a signed agreement someone uploaded.

    The file itself goes to S3 through the normal presign flow; this registers
    it against the vendor with its type and marks it signed, because a manual
    upload only ever happens once the paper is back.
    """
    if body.kind not in AGREEMENT_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown agreement: {body.kind}")
    vendor = db.query(Company).filter(
        Company.id == vendor_id, Company.company_type == "vendor",
        Company.deleted_at.is_(None),
    ).first()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")

    head = s3svc.head_object(body.s3_key)
    if not head:
        raise HTTPException(status_code=400, detail="That upload did not complete")

    # Version per (vendor, kind) so a re-signed agreement supersedes rather
    # than silently replacing — the old one stays readable.
    # MAX, not COUNT — same reasoning as both send paths: counting only live
    # rows reuses a version number after a soft-delete, and two different
    # files end up claiming to be the same version of the same agreement.
    prior = (
        db.query(func.max(Document.version))
        .filter(
            Document.entity_type == "company", Document.entity_id == vendor_id,
            Document.doc_type == body.kind,
        )
        .scalar()
    ) or 0
    now = datetime.now(timezone.utc)
    db.add(Document(
        entity_type="company", entity_id=vendor_id,
        name=body.name, s3_key=body.s3_key,
        content_type=body.content_type or head.get("ContentType"),
        size_bytes=head.get("ContentLength"),
        doc_type=body.kind, version=prior + 1,
        status="signed", signed_at=body.signed_at or now,
        uploaded_by=current["id"],
    ))
    log_activity(
        db, entity_type="company", entity_id=vendor_id,
        action=f"{body.kind}_signed", actor_id=current["id"],
        payload={"name": body.name, "version": prior + 1},
    )
    db.commit()
    return vendor_agreements(vendor_id, db=db, current=current)


@router.post("/vendor-agreements/{vendor_id}/send/{kind}", response_model=VendorAgreementsOut)
def send_vendor_agreement(
    vendor_id: str,
    kind: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Fill the template, email it to the vendor, and wait for the signed copy.

    The reply address carries a token, so the vendor simply replies with the
    signed document attached and it files itself — no portal, no login, and
    nobody re-uploading a file from their inbox.
    """
    from app.services.agreement_send import send_agreement

    # NDA or MSA only. `kind` comes straight off the URL, and send_agreement
    # itself accepts 'sow' (TEMPLATE_KINDS includes it) — so without this, a
    # hand-crafted /send/sow rendered a SOW with every deployment placeholder
    # blank, mailed it, and the signed copy came back into a pending_review
    # state no endpoint can approve. A SOW belongs to a deployment, not here.
    if kind not in AGREEMENT_KINDS:
        raise HTTPException(status_code=400, detail="Unknown agreement")

    vendor = db.query(Company).filter(
        Company.id == vendor_id, Company.company_type == "vendor",
        Company.deleted_at.is_(None),
    ).first()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")
    actor = db.query(User).filter(User.id == current["id"]).first()
    try:
        send_agreement(db, vendor=vendor, kind=kind, actor=actor)
    except ValueError as e:
        # No template uploaded, unknown kind, or no contact email — all things
        # the user can fix, so say which.
        raise HTTPException(status_code=400, detail=str(e))
    return vendor_agreements(vendor_id, db=db, current=current)


def _pending_doc(db: Session, vendor_id: str, document_id: str) -> Document:
    """A document that is genuinely this vendor's, genuinely an agreement, and
    genuinely awaiting review.

    Every clause matters. Without the entity check a document id from another
    company could be approved through this vendor's URL; without the doc_type
    check any file at all could be promoted into an agreement; without the
    status check an already-confirmed agreement could be re-approved or a
    rejection quietly reversed.
    """
    d = (
        db.query(Document)
        .filter(
            Document.id == document_id,
            Document.entity_type == "company",
            Document.entity_id == vendor_id,
            Document.deleted_at.is_(None),
        )
        .first()
    )
    if not d:
        raise HTTPException(status_code=404, detail="Document not found on this vendor")
    if d.doc_type not in AGREEMENT_KINDS:
        raise HTTPException(status_code=400, detail="That document is not an NDA or MSA")
    if d.status != "pending_review":
        raise HTTPException(
            status_code=400,
            detail="That document has already been dealt with — reload to see where it stands.",
        )
    return d


def _agreement_audience(
    db: Session, vendor_id: str, kind: str, fallback_id: Optional[str] = None
) -> List[str]:
    """Who hears about a review decision: whoever sent it, plus their manager.

    `fallback_id` catches the case where nobody sent it from the app — a paper
    signing uploaded by hand, or an agreement that predates this flow. Without
    it the audience is empty and the decision is silent, which is how a
    rejected NDA gets forgotten.
    """
    # The most recent send that names a sender. Two clauses earn their keep:
    # deleted_at, because a soft-deleted row would otherwise win the ordering
    # and name whoever sent something since removed; and the NULL filter,
    # because `.first()` on a row with no uploader would give up rather than
    # look at the send before it.
    tok_actor = (
        db.query(Document.uploaded_by)
        .filter(
            Document.entity_type == "company", Document.entity_id == vendor_id,
            Document.doc_type == kind, Document.status == "sent",
            Document.deleted_at.is_(None),
            Document.uploaded_by.isnot(None),
        )
        .order_by(Document.created_at.desc())
        .first()
    )
    ids = [tok_actor[0]] if tok_actor and tok_actor[0] else []
    if not ids and fallback_id:
        ids = [fallback_id]
    if ids:
        mgr = (
            db.query(User.manager_id, User.secondary_manager_id)
            .filter(User.id == ids[0])
            .first()
        )
        if mgr:
            ids += [m for m in mgr if m]
    return [
        u.id for u in db.query(User.id)
        .filter(User.id.in_([i for i in ids if i]), User.active.is_(True))
        .all()
    ] if ids else []


@router.post(
    "/vendor-agreements/{vendor_id}/review/{document_id}/approve",
    response_model=VendorAgreementsOut,
)
def approve_vendor_agreement(
    vendor_id: str,
    document_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Confirm a returned document IS the signed agreement.

    This is what makes `signed_at` mean something: it is set here, by a person
    who opened the file, and nowhere else on the inbound path.
    """
    vendor = _vendor_or_404(db, vendor_id)
    d = _pending_doc(db, vendor_id, document_id)

    d.status = "signed"
    # The date the vendor sent it back, not the date we got round to looking:
    # this goes into the SOW's "Agreement dated ___" clause, which should say
    # when the parties signed (Satish, 2026-08-29).
    d.signed_at = d.created_at
    label = _AGREEMENT_LABEL[d.doc_type]

    log_activity(
        db, entity_type="company", entity_id=vendor_id,
        action=f"{d.doc_type}_approved", actor_id=current["id"],
        payload={"name": d.name, "version": d.version},
    )
    targets = _agreement_audience(db, vendor_id, d.doc_type, fallback_id=current["id"])
    if targets:
        notify(
            db, user_ids=targets, actor_id=current["id"],
            kind="vendor_agreement_approved",
            title=f"{vendor.name}'s {label} is confirmed signed",
            entity_type="company", entity_id=vendor_id,
            also_email=True, email_link_path="/admin/vendors",
            party_targets={"recruiter": targets},
            email_context={
                "vendor_name": vendor.name, "agreement": label,
                "actor_name": current.get("name") or "Someone",
            },
        )
    db.commit()
    return vendor_agreements(vendor_id, db=db, current=current)


@router.post(
    "/vendor-agreements/{vendor_id}/review/{document_id}/reject",
    response_model=VendorAgreementsOut,
)
def reject_vendor_agreement(
    vendor_id: str,
    document_id: str,
    body: AgreementReject,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """What came back was not the signed agreement.

    The file is KEPT, marked rejected. Soft-deleting it would make the drawer
    silently revert to "not signed" with no trace of what arrived — which is
    the same class of unexplained record this whole flow exists to prevent.
    """
    vendor = _vendor_or_404(db, vendor_id)
    d = _pending_doc(db, vendor_id, document_id)

    d.status = "rejected"
    d.signed_at = None
    label = _AGREEMENT_LABEL[d.doc_type]
    reason = (body.reason or "").strip()[:1000]

    log_activity(
        db, entity_type="company", entity_id=vendor_id,
        action=f"{d.doc_type}_rejected", actor_id=current["id"],
        payload={"name": d.name, "version": d.version, "reason": reason or None},
    )
    targets = _agreement_audience(db, vendor_id, d.doc_type, fallback_id=current["id"])
    if targets:
        notify(
            db, user_ids=targets, actor_id=current["id"],
            kind="vendor_agreement_rejected",
            title=f"{vendor.name}'s {label} was not accepted",
            entity_type="company", entity_id=vendor_id,
            also_email=True, email_link_path="/admin/vendors",
            party_targets={"recruiter": targets},
            email_context={
                "vendor_name": vendor.name, "agreement": label,
                "actor_name": current.get("name") or "Someone",
            },
            email_note=reason or None, email_note_label="Reason",
        )
    db.commit()
    return vendor_agreements(vendor_id, db=db, current=current)


@router.post(
    "/vendor-agreements/{vendor_id}/request-resend/{kind}",
    response_model=VendorAgreementsOut,
)
def request_agreement_resend(
    vendor_id: str,
    kind: str,
    body: AgreementReject,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Ask the vendor to send the signed copy again, saying why.

    Reuses the send path wholesale, which mints a FRESH token — the same
    pattern as resending a requirement share. Note it does not revoke the old
    token: a reply to the earlier email still lands, and still lands in
    review, which is the safety net either way.
    """
    from app.services.agreement_send import send_agreement

    vendor = _vendor_or_404(db, vendor_id)
    if kind not in AGREEMENT_KINDS:
        raise HTTPException(status_code=400, detail="Unknown agreement")
    actor = db.query(User).filter(User.id == current["id"]).first()
    try:
        send_agreement(
            db, vendor=vendor, kind=kind, actor=actor,
            note=(body.reason or "").strip()[:1000] or None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return vendor_agreements(vendor_id, db=db, current=current)


@router.get("/vendor-timeline/{vendor_id}", response_model=List[VendorTimelineEvent])
def vendor_timeline(
    vendor_id: str,
    limit: int = 60,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """What has actually happened with this vendor.

    The drawer's Activity tab used the generic audit feed, which only ever
    holds `created` / field edits / `deleted` for a company — because every
    real vendor event (a float, a reply, profiles arriving) is logged against
    the JOB DESCRIPTION, not the vendor. So the tab answered "what row
    changed" when the question is "what have we done with these people".

    Built from the shares themselves rather than the audit log: the shares
    carry sent_at / viewed_at / responded_at as first-class columns, so the
    story is already there and needs no new writes or backfill.
    """
    vendor = db.query(Company).filter(
        Company.id == vendor_id, Company.company_type == "vendor",
        Company.deleted_at.is_(None),
    ).first()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")

    shares = (
        db.query(JDVendorShare)
        .filter(
            JDVendorShare.vendor_company_id == vendor_id,
            JDVendorShare.deleted_at.is_(None),
        )
        .order_by(JDVendorShare.sent_at.desc())
        .limit(limit)
        .all()
    )
    jd_ids = {s.jd_id for s in shares}
    jds = {
        j.id: j for j in db.query(JobDescription).filter(JobDescription.id.in_(jd_ids)).all()
    } if jd_ids else {}
    sender_ids = {s.sent_by_id for s in shares if s.sent_by_id}
    senders = {
        u.id: u.name for u in db.query(User.id, User.name).filter(User.id.in_(sender_ids)).all()
    } if sender_ids else {}

    events: List[VendorTimelineEvent] = []
    for s in shares:
        jd = jds.get(s.jd_id)
        code = jd.code if jd else None
        title_txt = s.sent_title or (jd.title if jd else "a requirement")
        rate = _money(s.monthly_rate, s.rate_currency)

        if s.sent_at:
            events.append(VendorTimelineEvent(
                at=s.sent_at, kind="floated",
                title=f"Floated {title_txt}",
                detail=" · ".join(filter(None, [
                    f"at {rate}" if rate else None,
                    "over WhatsApp" if s.channel == "whatsapp" else None,
                    f"to {s.contact_name or s.contact_email}",
                ])) or None,
                jd_id=s.jd_id, jd_code=code,
                actor_name=senders.get(s.sent_by_id),
            ))
        if s.viewed_at:
            events.append(VendorTimelineEvent(
                at=s.viewed_at, kind="viewed",
                title=f"Opened the link for {title_txt}",
                jd_id=s.jd_id, jd_code=code,
            ))
        if s.responded_at:
            n = s.profiles_received or 0
            events.append(VendorTimelineEvent(
                at=s.responded_at,
                kind="profiles" if n else ("declined" if s.status == "declined" else "replied"),
                title=(
                    f"Sent {n} profile{'s' if n != 1 else ''} for {title_txt}" if n
                    else f"Declined {title_txt}" if s.status == "declined"
                    else f"Replied on {title_txt}"
                ),
                # The note holds the whole back-and-forth; the timeline shows
                # the latest exchange, not the full transcript.
                detail=(s.response_note or "").strip().split("\n\n")[-1][:280] or None,
                jd_id=s.jd_id, jd_code=code,
            ))

    # The company audit rows still matter — "contact email added" explains why
    # a vendor suddenly became reachable — so they join the same stream.
    audit = (
        db.query(Activity)
        .filter(Activity.entity_type == "company", Activity.entity_id == vendor_id)
        .order_by(Activity.created_at.desc())
        .limit(limit)
        .all()
    )
    actor_ids = {a.actor_id for a in audit if a.actor_id}
    actors = {
        u.id: u.name for u in db.query(User.id, User.name).filter(User.id.in_(actor_ids)).all()
    } if actor_ids else {}
    for a in audit:
        events.append(VendorTimelineEvent(
            at=a.created_at, kind="record",
            title={"created": "Vendor added", "deleted": "Vendor removed"}.get(
                a.action, f"Record {a.action}"),
            detail=_audit_detail(a.payload),
            actor_name=actors.get(a.actor_id),
        ))

    events.sort(key=lambda e: e.at, reverse=True)
    return events[:limit]


def _audit_detail(payload: Optional[dict]) -> Optional[str]:
    """Field changes as prose, not a JSON dump."""
    if not payload:
        return None
    bits = []
    for k, v in payload.items():
        if isinstance(v, dict) and "before" in v and "after" in v:
            label = k.replace("_", " ")
            bits.append(f"{label}: {v['before'] or '—'} → {v['after'] or '—'}")
    return " · ".join(bits)[:280] or None


@router.get("/vendor-activity/scorecard", response_model=VendorScorecardOut)
def vendor_scorecard(
    days: Optional[int] = None,
    db: Session = Depends(get_db),
    _: dict = Depends(require("jds", "view")),
):
    """Which vendors are actually worth floating to.

    Activity (sent / viewed / responded) is easy but shallow; the columns that
    decide anything are `selected` — profiles the CLIENT picked — and
    `avg_margin`, budget minus what we showed that vendor. Both are internal.

    `days` windows everything to recent behaviour; omit for all-time."""
    since = datetime.now(timezone.utc) - timedelta(days=days) if days else None

    share_q = db.query(JDVendorShare).filter(JDVendorShare.deleted_at.is_(None))
    if since is not None:
        share_q = share_q.filter(JDVendorShare.sent_at >= since)
    shares = share_q.all()
    if not shares:
        return VendorScorecardOut(rows=[], window_days=days, total_requirements=0)

    vendor_ids = {s.vendor_company_id for s in shares}
    vendors = {
        v.id: v for v in db.query(Company).filter(Company.id.in_(vendor_ids)).all()
    }
    # Budget per requirement, for the margin figure.
    jd_ids = {s.jd_id for s in shares}
    budgets = dict(
        db.query(JobDescription.id, JobDescription.budget_monthly)
        .filter(JobDescription.id.in_(jd_ids)).all()
    )

    # Outcomes: profiles this vendor supplied, and how many the client picked.
    # Joined through the candidate, so it counts profiles however they arrived
    # — portal, email, or added by hand — not just portal submissions.
    outcome_rows = (
        db.query(
            Candidate.vendor_company_id,
            func.count(JDAssignment.id),
            func.count(JDAssignment.id).filter(JDAssignment.status == "placed"),
            func.count(JDAssignment.id).filter(
                JDAssignment.status.in_(["submitted", "interviewing", "offered"])
            ),
        )
        .join(Candidate, Candidate.id == JDAssignment.candidate_id)
        .filter(
            Candidate.vendor_company_id.in_(vendor_ids),
            JDAssignment.deleted_at.is_(None),
            Candidate.deleted_at.is_(None),
        )
        .group_by(Candidate.vendor_company_id)
        .all()
    )
    outcomes = {vid: (tot, placed, inproc) for vid, tot, placed, inproc in outcome_rows}

    by_vendor: dict[str, list[JDVendorShare]] = {}
    for s in shares:
        by_vendor.setdefault(s.vendor_company_id, []).append(s)

    rows: List[VendorScorecardRow] = []
    for vid, vshares in by_vendor.items():
        v = vendors.get(vid)
        if not v:
            continue
        sent = len(vshares)
        viewed = sum(1 for s in vshares if s.viewed_at or s.status in ("viewed", "responded"))
        responded = sum(1 for s in vshares if s.responded_at or s.status == "responded")

        # Median, not mean: one vendor who replied after three weeks shouldn't
        # define the typical experience of working with them.
        lags = sorted(
            (s.responded_at - s.sent_at).total_seconds() / 3600
            for s in vshares if s.responded_at and s.sent_at and s.responded_at >= s.sent_at
        )
        median_hours = None
        if lags:
            mid = len(lags) // 2
            median_hours = round(lags[mid] if len(lags) % 2 else (lags[mid - 1] + lags[mid]) / 2, 1)

        rated = [s.monthly_rate for s in vshares if s.monthly_rate is not None]
        margins = [
            budgets[s.jd_id] - s.monthly_rate
            for s in vshares
            if s.monthly_rate is not None and budgets.get(s.jd_id) is not None
        ]
        total, placed, inproc = outcomes.get(vid, (0, 0, 0))

        rows.append(VendorScorecardRow(
            vendor_company_id=vid, vendor_name=v.name, priority=v.priority,
            requirements_sent=sent, viewed=viewed, responded=responded,
            profiles=int(total or 0), in_process=int(inproc or 0), selected=int(placed or 0),
            response_rate=round(responded / sent * 100, 1) if sent else None,
            selection_rate=round((placed or 0) / total * 100, 1) if total else None,
            median_response_hours=median_hours,
            avg_shared_rate=round(sum(rated) / len(rated)) if rated else None,
            avg_margin=round(sum(margins) / len(margins)) if margins else None,
            last_shared_at=max((s.sent_at for s in vshares if s.sent_at), default=None),
        ))

    # Best first: selections, then responsiveness — activity alone ranks a
    # vendor who receives everything and delivers nothing far too highly.
    rows.sort(key=lambda r: (r.selected, r.response_rate or 0, r.profiles), reverse=True)
    return VendorScorecardOut(
        rows=rows, window_days=days, total_requirements=len({s.jd_id for s in shares}),
    )


@router.post("/{jd_id}/vendor-shares/preview", response_model=VendorSharePreviewOut)
def preview_share(
    jd_id: str,
    body: VendorSharePreview,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    """Render the actual email, not an approximation — what you see here is what
    the vendor receives."""
    _jd_or_404(db, jd_id)
    subject, html, text = _build_email(
        title=body.sent_title, description=body.sent_description,
        rate=body.monthly_rate, currency=body.rate_currency,
        contact_name=body.contact_name, reply_to=None,
        sender_name=current.get("name"),
    )
    return VendorSharePreviewOut(
        subject=subject, html=html, text=text,
        whatsapp_text=_whatsapp_text(
            body.sent_title, body.sent_description, body.monthly_rate, body.rate_currency,
        ),
    )


@router.get("/{jd_id}/vendor-shares", response_model=VendorShareListOut)
def list_shares(
    jd_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    jd = _jd_or_404(db, jd_id)
    rows = (
        db.query(JDVendorShare)
        .filter(JDVendorShare.jd_id == jd_id, JDVendorShare.deleted_at.is_(None))
        .order_by(JDVendorShare.created_at.desc())
        .all()
    )
    return VendorShareListOut(
        rows=[_share_out(db, s) for s in rows],
        budget_monthly=jd.budget_monthly,
        budget_currency=jd.budget_currency,
    )


@router.post("/{jd_id}/vendor-shares", response_model=List[VendorShareOut])
def create_shares(
    jd_id: str,
    body: VendorShareCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """Send one edited snapshot to N vendors. Re-sending to a vendor already on
    this requirement is allowed — rates get renegotiated — so this appends
    rather than deduping."""
    jd = _jd_or_404(db, jd_id)
    if not body.targets:
        raise HTTPException(status_code=400, detail="Pick at least one vendor contact")
    if not body.sent_title.strip():
        raise HTTPException(status_code=400, detail="The requirement needs a title")

    settings = get_settings()
    created: List[JDVendorShare] = []
    now = datetime.now(timezone.utc)

    for t in body.targets:
        vendor = db.query(Company).filter(
            Company.id == t.vendor_company_id,
            Company.company_type == "vendor",
            Company.deleted_at.is_(None),
        ).first()
        if not vendor:
            continue
        # Hash at rest + an expiry: a reply address is a credential, and one
        # that never expires would let an old email attach profiles forever.
        token, token_hash, expires_at = make_reply_token()
        share = JDVendorShare(
            jd_id=jd.id, vendor_company_id=vendor.id,
            contact_email=t.contact_email, contact_name=t.contact_name,
            sent_title=scrub_client(body.sent_title.strip(), _client_name(db, jd)) or body.sent_title.strip(),
            sent_description=(body.sent_description or "").strip() or None,
            monthly_rate=body.monthly_rate,
            rate_currency=body.rate_currency or "INR",
            channel=body.channel or "email",
            status="sent",
            reply_token_hash=token_hash,
            reply_expires_at=expires_at,
            sent_by_id=current["id"],
            sent_at=now,
        )
        db.add(share)
        db.flush()

        # WhatsApp shares are sent by the recruiter from their own phone, so
        # only the email channel queues mail.
        if share.channel == "email":
            reply_to = f"jd-{token}@{REPLY_DOMAIN}"
            portal_url = f"{settings.frontend_url.rstrip('/')}/vendor-portal?t={token}"
            subject, html, text = _build_email(
                title=share.sent_title, description=share.sent_description,
                rate=share.monthly_rate, currency=share.rate_currency,
                contact_name=share.contact_name, reply_to=reply_to,
                portal_url=portal_url,
                sender_name=current.get("name"), vendor_email=share.contact_email,
            )
            queue_email(
                db, kind="vendor_requirement_share", to_email=share.contact_email,
                subject=subject, html=html, text=text, audience="vendor", from_name=f"{current.get('name') or 'Acme Software'} · Acme Software",
                entity_type="job_description", entity_id=jd.id,
                reply_to=reply_to,
                dedupe_key=f"vendor-share:{share.id}",
            )
        created.append(share)

    if not created:
        raise HTTPException(status_code=400, detail="No valid vendors in the selection")

    log_activity(
        db, entity_type="job_description", entity_id=jd.id, action="floated_to_vendors",
        actor_id=current["id"],
        payload={
            "vendors": len(created),
            "channel": body.channel,
            "rate": body.monthly_rate,
            "currency": body.rate_currency,
        },
    )
    jd.updated_at = now  # floating is work on the requirement (AUT-17)
    db.commit()
    return [_share_out(db, s) for s in created]


@router.patch("/vendor-shares/item/{share_id}", response_model=VendorShareOut)
def update_share(
    share_id: str,
    body: VendorShareStatusUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """Record what a vendor said back. Until Phase 3 reads replies automatically,
    the recruiter marks this from the WhatsApp or email they received."""
    s = db.query(JDVendorShare).filter(
        JDVendorShare.id == share_id, JDVendorShare.deleted_at.is_(None)
    ).first()
    if not s:
        raise HTTPException(status_code=404, detail="Share not found")
    if body.status:
        if body.status not in ("sent", "viewed", "responded", "declined"):
            raise HTTPException(status_code=400, detail=f"Unknown status: {body.status}")
        s.status = body.status
        if body.status == "responded" and not s.responded_at:
            s.responded_at = datetime.now(timezone.utc)
        # Undoing a mis-click must not leave a reply timestamp behind: the
        # scorecard reads responded_at for its median response time, so a
        # share reverted to sent/viewed would otherwise still count as a
        # reply that never happened. Only clear a timestamp we inferred —
        # a real inbound reply (Phase 3) also writes response_note.
        if body.status in ("sent", "viewed") and not s.response_note:
            s.responded_at = None
    if body.response_note is not None:
        s.response_note = body.response_note or None
    db.commit()
    db.refresh(s)
    return _share_out(db, s)


@router.get("/vendor-shares/item/{share_id}/detail", response_model=VendorShareDetail)
def share_detail(
    share_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "view")),
):
    """What this vendor actually sent back: their message, the profiles that
    came from this float, and each quoted rate. Previously the reply text sat
    in the database with nothing rendering it."""
    s = db.query(JDVendorShare).filter(
        JDVendorShare.id == share_id, JDVendorShare.deleted_at.is_(None)
    ).first()
    if not s:
        raise HTTPException(status_code=404, detail="Share not found")

    rows = (
        db.query(JDAssignment, Candidate)
        .join(Candidate, Candidate.id == JDAssignment.candidate_id)
        .filter(
            JDAssignment.vendor_share_id == s.id,
            JDAssignment.deleted_at.is_(None),
        )
        .order_by(JDAssignment.created_at.desc())
        .all()
    )
    # Older rows (before provenance existed) have no vendor_share_id — fall
    # back to "this vendor's profiles on this requirement" so nothing is
    # invisible just because it predates the column.
    if not rows:
        rows = (
            db.query(JDAssignment, Candidate)
            .join(Candidate, Candidate.id == JDAssignment.candidate_id)
            .filter(
                JDAssignment.jd_id == s.jd_id,
                Candidate.vendor_company_id == s.vendor_company_id,
                JDAssignment.deleted_at.is_(None),
            )
            .order_by(JDAssignment.created_at.desc())
            .all()
        )

    jd = db.query(JobDescription).filter(JobDescription.id == s.jd_id).first()
    margin = (
        jd.budget_monthly - s.monthly_rate
        if jd and jd.budget_monthly is not None and s.monthly_rate is not None
        else None
    )
    return VendorShareDetail(
        share=_share_out(db, s),
        profiles=[
            VendorShareProfile(
                assignment_id=a.id, candidate_id=c.id,
                candidate_name=c.full_name, candidate_email=c.primary_email,
                status=a.status,
                quoted_monthly_rate=a.quoted_monthly_rate,
                quoted_currency=a.quoted_currency or s.rate_currency,
                resume_document_id=c.resume_document_id,
                source=c.source, notes=a.notes,
                submitted_at=a.submitted_at,
            )
            for a, c in rows
        ],
        margin=margin,
    )


@router.post("/vendor-shares/item/{share_id}/resend", response_model=VendorShareOut)
def resend_share(
    share_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """Send the same snapshot again with a FRESH token — the old link stops
    working at once. This is what makes a 21-day expiry livable: an expired or
    lost link is one click to fix, not a lost submission."""
    s = db.query(JDVendorShare).filter(
        JDVendorShare.id == share_id, JDVendorShare.deleted_at.is_(None)
    ).first()
    if not s:
        raise HTTPException(status_code=404, detail="Share not found")
    settings = get_settings()
    token, token_hash, expires_at = make_reply_token()
    s.reply_token_hash = token_hash
    s.reply_expires_at = expires_at
    s.status = "sent"
    s.sent_at = datetime.now(timezone.utc)
    s.viewed_at = None
    reply_to = f"jd-{token}@{REPLY_DOMAIN}"
    portal_url = f"{settings.frontend_url.rstrip('/')}/vendor-portal?t={token}"
    subject, html, text = _build_email(
        title=s.sent_title, description=s.sent_description,
        rate=s.monthly_rate, currency=s.rate_currency,
        contact_name=s.contact_name, reply_to=reply_to, portal_url=portal_url,
        sender_name=current.get("name"), vendor_email=s.contact_email,
    )
    queue_email(
        db, kind="vendor_requirement_share", to_email=s.contact_email,
        subject=subject, html=html, text=text, audience="vendor", from_name=f"{current.get('name') or 'Acme Software'} · Acme Software",
        entity_type="job_description", entity_id=s.jd_id,
        reply_to=reply_to,
        # New dedupe key per send, or the outbox would swallow the resend.
        dedupe_key=f"vendor-share:{s.id}:{token_hash[:12]}",
    )
    db.commit()
    db.refresh(s)
    return _share_out(db, s)


@router.delete("/vendor-shares/item/{share_id}")
def delete_share(
    share_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("jds", "edit")),
):
    """Soft-delete: the email already went out, so this removes it from the
    working view without pretending it never happened."""
    s = db.query(JDVendorShare).filter(
        JDVendorShare.id == share_id, JDVendorShare.deleted_at.is_(None)
    ).first()
    if not s:
        raise HTTPException(status_code=404, detail="Share not found")
    s.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True}
