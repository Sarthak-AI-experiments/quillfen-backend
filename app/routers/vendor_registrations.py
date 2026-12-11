"""Vendor self-registration.

Internal (/vendor-registrations): invite by email, the review queue, edit
before approval, approve / ask for changes / decline, resend, withdraw.
Public (/vendor-register): the vendor's own form behind a token — read, autosave,
upload papers, submit, ask for a fresh link.

The row is the form. Approve is the only thing that creates a vendor.
"""
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, EmailStr
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.database import get_db
from app.models.company import Company, CompanyContact
from app.models.document import Document
from app.models.user import User
from app.models.vendor_registration import STATUSES, VendorRegistration
from app.services import s3 as s3svc
from app.services.screening_tokens import hash_token

log = logging.getLogger(__name__)

router = APIRouter(prefix="/vendor-registrations", tags=["Vendor registrations"])
public_router = APIRouter(prefix="/vendor-register", tags=["Vendor registration (public)"])

INVITE_DAYS = 14
DOC_TYPES = ("gst", "pan", "msme", "company_profile", "cancelled_cheque", "other")
REQUIRED = [
    ("company", "legal_name", "Legal name"), ("company", "address", "Registered address"),
    ("company", "city", "City"), ("company", "country", "Country"),
    ("contacts", "spoc_name", "Primary contact"), ("contacts", "spoc_email", "Primary contact email"),
    ("contacts", "spoc_phone", "Primary contact mobile"),
    ("contacts", "signatory_name", "Authorised signatory"), ("contacts", "signatory_email", "Signatory email"),
    ("capabilities", "vendor_type", "Vendor type"), ("capabilities", "skills", "Skills"),
    ("commercials", "gstin", "GSTIN"), ("commercials", "pan", "PAN"),
]
REQUIRED_DOCS = ("gst", "pan")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ist(dt: Optional[datetime]) -> str:
    if not dt:
        return ""
    from zoneinfo import ZoneInfo
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%a %-d %b %Y")


def _mint(reg: VendorRegistration) -> str:
    token = secrets.token_urlsafe(32)
    reg.token_hash = hash_token(token)
    reg.expires_at = _now() + timedelta(days=INVITE_DAYS)
    return token


def _link(token: str) -> str:
    from app.config import get_settings
    return f"{get_settings().frontend_url.rstrip('/')}/vendor-register?t={token}"


def _docs(db: Session, reg_id: str) -> list[dict]:
    rows = db.query(Document).filter(Document.entity_type == "vendor_registration", Document.entity_id == reg_id,
                                     Document.deleted_at.is_(None)).order_by(Document.created_at.asc()).all()
    return [{"id": d.id, "name": d.name, "doc_type": d.doc_type, "size_bytes": d.size_bytes,
             "at": d.created_at.isoformat() if d.created_at else None} for d in rows]


def _missing(reg: VendorRegistration, docs: list[dict]) -> list[str]:
    p = reg.payload or {}
    out = [label for sec, key, label in REQUIRED if not (p.get(sec) or {}).get(key)]
    have = {d["doc_type"] for d in docs}
    out += [f"{t.upper()} certificate" for t in REQUIRED_DOCS if t not in have]
    from app.services.vendor_duplicates import is_free_mail
    ct = p.get("contacts") or {}
    if is_free_mail(ct.get("spoc_email")) or is_free_mail(ct.get("signatory_email")):
        out.insert(0, "Company email address (personal mailboxes aren't accepted)")
    if not (p.get("declaration") or {}).get("accepted"):
        out.append("Declaration")
    return out


def _out(db: Session, reg: VendorRegistration, names: dict | None = None) -> dict:
    names = names or {}
    docs = _docs(db, reg.id)
    p = reg.payload or {}
    return {
        "id": reg.id, "status": reg.status, "expires_at": reg.expires_at.isoformat() if reg.expires_at else None,
        "expired": bool(reg.expires_at and reg.expires_at < _now() and reg.status in ("invited", "changes_requested")),
        "contact_email": reg.contact_email, "contact_name": reg.contact_name, "company_hint": reg.company_hint,
        "company_name": (p.get("company") or {}).get("legal_name") or reg.company_hint,
        "invite_note": reg.invite_note, "review_note": reg.review_note, "payload": p,
        "documents": docs, "missing": _missing(reg, docs),
        "invited_by": reg.invited_by, "invited_by_name": names.get(reg.invited_by),
        "reviewed_by_name": names.get(reg.reviewed_by), "company_id": reg.company_id,
        "invited_at": reg.invited_at.isoformat() if reg.invited_at else None,
        "last_saved_at": reg.last_saved_at.isoformat() if reg.last_saved_at else None,
        "submitted_at": reg.submitted_at.isoformat() if reg.submitted_at else None,
        "reviewed_at": reg.reviewed_at.isoformat() if reg.reviewed_at else None,
    }


def _send_invite(db: Session, reg: VendorRegistration, token: str, current: dict, resend: bool = False) -> None:
    from app.services.email_outbox import queue_email
    from app.services.email_templates import render_notification
    from app.services.unsubscribe import unsubscribe_url
    inviter = (current.get("name") or "Acme Software").strip()
    until = _ist(reg.expires_at)
    who = reg.company_hint or "your company"
    html, text = render_notification(
        heading="Complete your Acme vendor profile",
        recipient_name=(reg.contact_name or "").split(" ")[0] or None,
        lead=(f"{inviter} at Acme Software has invited {who} to register as a vendor. "
              "It takes about ten minutes; you can save and come back with the same link."),
        details=[("Link valid until", until), ("Invited by", inviter)],
        note=reg.invite_note or None, note_label=f"A line from {inviter.split(' ')[0]}",
        cta_url=_link(token), cta_label="Complete your profile",
        tone="info", badge="🧾", kind_label="Vendor registration", audience="vendor",
        sender_name=inviter, sender_email=current.get("email"),
        unsubscribe_url=unsubscribe_url(reg.contact_email),
        preheader=f"Vendor registration · link valid until {until}",
        kind="vendor_registration_invite", db=db,
        template_context={"inviter": inviter, "company": who, "until": until},
    )
    queue_email(
        db, kind="vendor_registration_invite", to_email=reg.contact_email,
        subject=("Reminder: " if resend else "") + f"Complete your Acme vendor profile — link valid until {until}",
        html=html, text=text, audience="vendor",
        from_name=f"{inviter} · Acme Software", reply_to=current.get("email"),
        entity_type="vendor_registration", entity_id=reg.id,
    )


def _notify_vendor(db: Session, reg: VendorRegistration, kind: str, subject: str, heading: str, lead: str,
                   note: Optional[str], current: dict, cta_url: Optional[str], cta_label: str, tone: str) -> None:
    from app.services.email_outbox import queue_email
    from app.services.email_templates import render_notification
    from app.services.unsubscribe import unsubscribe_url
    inviter = (current.get("name") or "Acme Software").strip()
    html, text = render_notification(
        heading=heading, recipient_name=(reg.contact_name or "").split(" ")[0] or None, lead=lead,
        note=note or None, note_label="Note from Acme", cta_url=cta_url, cta_label=cta_label,
        tone=tone, badge="🧾", kind_label="Vendor registration", audience="vendor", sender_name=inviter, sender_email=current.get("email"),
        unsubscribe_url=unsubscribe_url(reg.contact_email), kind=kind, db=db,
        template_context={"company": (reg.payload.get("company") or {}).get("legal_name") or reg.company_hint or "", "note": note or ""},
    )
    queue_email(db, kind=kind, to_email=reg.contact_email, subject=subject, html=html, text=text, audience="vendor",
                from_name=f"{inviter} · Acme Software", reply_to=current.get("email"),
                entity_type="vendor_registration", entity_id=reg.id)


def _notify_team(db: Session, reg: VendorRegistration, kind: str, title: str, body: Optional[str]) -> None:
    from app.services.notifications import notify
    targets = [reg.invited_by] if reg.invited_by else []
    if not targets:
        return
    company = (reg.payload.get("company") or {}).get("legal_name") or reg.company_hint or reg.contact_email
    notify(db, user_ids=[], actor_id=None, kind=kind, title=title, body=body,
           entity_type="vendor_registration", entity_id=reg.id,
           also_email=True, email_link_path=f"/admin/vendors/registrations?open={reg.id}",
           party_targets={"inviter": targets},
           email_context={"company": company, "contact": reg.contact_name or reg.contact_email},
           email_dedupe_key=f"vendor-reg-{kind}:{reg.id}:{reg.submitted_at.isoformat() if reg.submitted_at else ''}",
           bd_copy=False)


# ── Internal ────────────────────────────────────────────────────────────────

class InviteBody(BaseModel):
    emails: list[EmailStr]
    contact_name: Optional[str] = None
    company_hint: Optional[str] = None
    note: Optional[str] = None


@router.post("/invite")
def invite(body: InviteBody, db: Session = Depends(get_db), current: dict = Depends(require("vendors", "edit"))):
    from app.services.vendor_duplicates import is_free_mail, FREE_MAIL_MESSAGE
    bad = [str(e) for e in body.emails if is_free_mail(str(e))]
    if bad:
        raise HTTPException(status_code=400, detail=f"{FREE_MAIL_MESSAGE} ({', '.join(bad)})")
    made = []
    for email in body.emails:
        e = str(email).strip().lower()
        open_reg = db.query(VendorRegistration).filter(
            func.lower(VendorRegistration.contact_email) == e,
            VendorRegistration.status.in_(("invited", "submitted", "changes_requested"))).first()
        if open_reg:
            # Same person, still in flight: refresh the link rather than fork a second form.
            token = _mint(open_reg)
            if body.note: open_reg.invite_note = body.note.strip() or open_reg.invite_note
            _send_invite(db, open_reg, token, current, resend=True)
            made.append(open_reg)
            continue
        vendor = db.query(Company).filter(Company.company_type == "vendor", Company.deleted_at.is_(None),
                                          or_(func.lower(Company.spoc_email) == e, func.lower(Company.primary_email) == e)).first()
        if vendor:
            raise HTTPException(status_code=409, detail=f"{e} already belongs to vendor {vendor.name}")
        reg = VendorRegistration(contact_email=e, contact_name=(body.contact_name or "").strip() or None,
                                 company_hint=(body.company_hint or "").strip() or None,
                                 invite_note=(body.note or "").strip() or None, invited_by=current["id"],
                                 payload={"contacts": {"spoc_email": e, "spoc_name": (body.contact_name or "").strip() or None},
                                          "company": {"brand": (body.company_hint or "").strip() or None},
                                          "commercials": {"payment_terms_days": 45}})
        db.add(reg); db.flush()
        token = _mint(reg)
        _send_invite(db, reg, token, current)
        made.append(reg)
    db.commit()
    names = dict(db.query(User.id, User.name).filter(User.id.in_({r.invited_by for r in made if r.invited_by})).all())
    return [_out(db, r, names) for r in made]


@router.get("")
def list_registrations(status: Optional[str] = None, db: Session = Depends(get_db),
                       _: dict = Depends(require("vendors", "view"))):
    q = db.query(VendorRegistration)
    if status:
        q = q.filter(VendorRegistration.status.in_(status.split(",")))
    rows = q.order_by(VendorRegistration.updated_at.desc()).limit(300).all()
    uids = {r.invited_by for r in rows if r.invited_by} | {r.reviewed_by for r in rows if r.reviewed_by}
    names = dict(db.query(User.id, User.name).filter(User.id.in_(uids)).all()) if uids else {}
    counts = dict(db.query(VendorRegistration.status, func.count(VendorRegistration.id)).group_by(VendorRegistration.status).all())
    return {"rows": [_out(db, r, names) for r in rows], "counts": counts}


def _get(db: Session, reg_id: str) -> VendorRegistration:
    reg = db.get(VendorRegistration, reg_id)
    if not reg:
        raise HTTPException(status_code=404, detail="Registration not found")
    return reg


@router.get("/{reg_id}")
def get_registration(reg_id: str, db: Session = Depends(get_db), _: dict = Depends(require("vendors", "view"))):
    reg = _get(db, reg_id)
    names = dict(db.query(User.id, User.name).filter(User.id.in_([x for x in (reg.invited_by, reg.reviewed_by) if x])).all())
    from app.services.vendor_duplicates import find_vendor_duplicates
    p = reg.payload or {}
    dup = find_vendor_duplicates(
        db, email=(p.get("contacts") or {}).get("spoc_email") or reg.contact_email,
        website=(p.get("company") or {}).get("website"),
        name=(p.get("company") or {}).get("legal_name") or reg.company_hint,
        gstin=(p.get("commercials") or {}).get("gstin"), pan=(p.get("commercials") or {}).get("pan"),
        exclude_registration_id=reg.id)
    return {**_out(db, reg, names), "duplicates": dup}


class PayloadPatch(BaseModel):
    payload: dict


@router.patch("/{reg_id}")
def edit_registration(reg_id: str, body: PayloadPatch, db: Session = Depends(get_db),
                      _: dict = Depends(require("vendors", "edit"))):
    """Reviewers correct fields in place before approving — a typo never becomes a support loop."""
    reg = _get(db, reg_id)
    if reg.status in ("approved", "declined", "withdrawn"):
        raise HTTPException(status_code=409, detail="This registration is closed")
    merged = dict(reg.payload or {})
    for sec, vals in (body.payload or {}).items():
        if isinstance(vals, dict):
            merged[sec] = {**(merged.get(sec) or {}), **vals}
        else:
            merged[sec] = vals
    reg.payload = merged
    db.commit()
    return _out(db, reg)


@router.post("/{reg_id}/resend")
def resend(reg_id: str, db: Session = Depends(get_db), current: dict = Depends(require("vendors", "edit"))):
    """Lost email, expired link, or 'please have another look': a fresh link, another 14 days."""
    reg = _get(db, reg_id)
    if reg.status in ("approved", "declined", "withdrawn"):
        raise HTTPException(status_code=409, detail="This registration is closed")
    token = _mint(reg)
    _send_invite(db, reg, token, current, resend=True)
    db.commit()
    return _out(db, reg)


class NoteBody(BaseModel):
    note: Optional[str] = None


@router.post("/{reg_id}/changes")
def ask_changes(reg_id: str, body: NoteBody, db: Session = Depends(get_db), current: dict = Depends(require("vendors", "edit"))):
    reg = _get(db, reg_id)
    if reg.status not in ("submitted", "changes_requested", "invited"):
        raise HTTPException(status_code=409, detail="Nothing to send back")
    reg.status = "changes_requested"; reg.review_note = (body.note or "").strip() or None
    reg.reviewed_by = current["id"]; reg.reviewed_at = _now()
    token = _mint(reg)
    _notify_vendor(db, reg, "vendor_registration_changes",
                   subject="A few changes needed on your Acme vendor profile",
                   heading="A few changes before we can approve",
                   lead=f"Thanks for registering. We need a small update before approval — the link below reopens your form, valid until {_ist(reg.expires_at)}.",
                   note=reg.review_note, current=current, cta_url=_link(token), cta_label="Update your profile", tone="warning")
    db.commit()
    return _out(db, reg)


@router.post("/{reg_id}/decline")
def decline(reg_id: str, body: NoteBody, db: Session = Depends(get_db), current: dict = Depends(require("vendors", "edit"))):
    reg = _get(db, reg_id)
    if reg.status in ("approved", "declined", "withdrawn"):
        raise HTTPException(status_code=409, detail="This registration is closed")
    reg.status = "declined"; reg.review_note = (body.note or "").strip() or None
    reg.reviewed_by = current["id"]; reg.reviewed_at = _now(); reg.token_hash = None
    _notify_vendor(db, reg, "vendor_registration_declined",
                   subject="Your Acme vendor registration",
                   heading="We won't be proceeding right now",
                   lead="Thank you for taking the time to register. We're not able to onboard new vendors for this profile at the moment.",
                   note=reg.review_note, current=current, cta_url=None, cta_label="", tone="info")
    db.commit()
    return _out(db, reg)


@router.post("/{reg_id}/withdraw")
def withdraw(reg_id: str, db: Session = Depends(get_db), current: dict = Depends(require("vendors", "edit"))):
    reg = _get(db, reg_id)
    if reg.status == "approved":
        raise HTTPException(status_code=409, detail="Already approved")
    reg.status = "withdrawn"; reg.token_hash = None; reg.reviewed_by = current["id"]; reg.reviewed_at = _now()
    db.commit()
    return _out(db, reg)


@router.get("/{reg_id}/documents/{doc_id}/url")
def registration_document_url(reg_id: str, doc_id: str, db: Session = Depends(get_db), _: dict = Depends(require("vendors", "view"))):
    reg = _get(db, reg_id)
    d = db.query(Document).filter(Document.id == doc_id, Document.entity_type.in_(("vendor_registration", "company")),
                                  Document.entity_id.in_([reg.id] + ([reg.company_id] if reg.company_id else [])),
                                  Document.deleted_at.is_(None)).first()
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    return {"url": s3svc.presign_get(d.s3_key, d.name, inline=True), "filename": d.name}


class ApproveBody(BaseModel):
    owner_id: Optional[str] = None
    priority: Optional[str] = None            # A | B | C
    commission_value: Optional[float] = None
    commission_unit: Optional[str] = None     # percent | amount
    agreement_kind: Optional[str] = None      # one of TEMPLATE_KINDS, or None to skip
    notes: Optional[str] = None
    merge_into_company_id: Optional[str] = None   # add to an existing vendor instead of creating one


@router.post("/{reg_id}/approve")
def approve(reg_id: str, body: ApproveBody, db: Session = Depends(get_db), current: dict = Depends(require("vendors", "edit"))):
    """One press: vendor company + contacts + documents re-homed + agreement sent."""
    from app.models.agreement_template import TEMPLATE_KINDS
    reg = _get(db, reg_id)
    if reg.status == "approved":
        raise HTTPException(status_code=409, detail="Already approved")
    if reg.status in ("declined", "withdrawn"):
        raise HTTPException(status_code=409, detail="This registration is closed")
    docs = _docs(db, reg.id)
    missing = [m for m in _missing(reg, docs) if m != "Declaration"]
    if missing:
        raise HTTPException(status_code=400, detail="Still missing: " + ", ".join(missing))
    if body.agreement_kind and body.agreement_kind not in TEMPLATE_KINDS:
        raise HTTPException(status_code=400, detail="Unknown agreement kind")
    p = reg.payload or {}
    co, ct, cap, com = (p.get("company") or {}), (p.get("contacts") or {}), (p.get("capabilities") or {}), (p.get("commercials") or {})
    vtypes = cap.get("vendor_type") or []
    vendor_type = "both" if len(vtypes) > 1 else (vtypes[0] if vtypes else None)
    from app.services.vendor_duplicates import find_vendor_duplicates
    dup = find_vendor_duplicates(db, email=ct.get("spoc_email") or reg.contact_email, website=co.get("website"),
                                 name=co.get("legal_name") or reg.company_hint, gstin=com.get("gstin"), pan=com.get("pan"),
                                 exclude_registration_id=reg.id)
    if body.merge_into_company_id:
        c = db.query(Company).filter(Company.id == body.merge_into_company_id, Company.company_type == "vendor",
                                     Company.deleted_at.is_(None)).first()
        if not c:
            raise HTTPException(status_code=404, detail="That vendor no longer exists")
        # Same legal entity, new people: contacts and papers join the existing record.
        cf = dict(c.custom_fields or {})
        for k, v in (("gstin", com.get("gstin")), ("pan", com.get("pan")), ("msme", com.get("msme"))):
            if v and not cf.get(k):
                cf[k] = v
        cf.setdefault("registrations", []); cf["registrations"] = list(cf["registrations"]) + [reg.id]
        c.custom_fields = cf
        if not c.spoc_email and ct.get("spoc_email"):
            c.spoc_name, c.spoc_email, c.spoc_phone = ct.get("spoc_name"), ct.get("spoc_email"), ct.get("spoc_phone")
        if not c.website and co.get("website"):
            c.website = co.get("website")
        merged = True
    else:
        blockers = [h for h in dup["vendors"] if h["strength"] == "block"]
        if blockers:
            raise HTTPException(status_code=409, detail=f"{blockers[0]['name']} has the same GSTIN/PAN — approve as a merge into it, or decline.")
        merged = False
        vendor_name = (co.get("legal_name") or reg.company_hint or reg.contact_email).strip()
        from app.services.company_names import find_same_name
        clash = find_same_name(db, "vendor", vendor_name)
        if clash:
            raise HTTPException(status_code=409, detail=f"A vendor named \u201c{clash.name}\u201d already exists — approve as a merge into it, or decline.")
        c = Company(
        company_type="vendor", name=vendor_name,
        website=co.get("website") or None, linkedin_url=co.get("linkedin") or None,
        address=co.get("address") or None, city=co.get("city") or None, state=co.get("state") or None,
        country=co.get("country") or None,
        hq_location=", ".join(x for x in (co.get("city"), co.get("state")) if x) or None,
        primary_email=ct.get("spoc_email") or reg.contact_email, primary_phone=ct.get("spoc_phone") or None,
        spoc_name=ct.get("spoc_name") or reg.contact_name, spoc_email=ct.get("spoc_email") or reg.contact_email,
        spoc_phone=ct.get("spoc_phone") or None,
        vendor_type=vendor_type, payment_terms_days=int(com.get("payment_terms_days") or 45),
        commission_value=body.commission_value, commission_unit=body.commission_unit,
        priority=body.priority or "B", status="active", notes=body.notes or None,
        tags=cap.get("skills") or None, owner_id=body.owner_id or reg.invited_by or current["id"], created_by=current["id"],
        custom_fields={k: v for k, v in {
            "brand": co.get("brand"), "founded_year": co.get("founded_year"), "team_size": co.get("team_size"),
            "bench_size": cap.get("bench_size"), "locations": cap.get("locations"), "markup": com.get("markup"),
            "gstin": com.get("gstin"), "pan": com.get("pan"), "msme": com.get("msme"),
            "registered_via": "self-registration", "registration_id": reg.id,
        }.items() if v not in (None, "", [])},
        )
        db.add(c)
    db.flush()
    existing_emails = {(e or "").lower() for (e,) in db.query(CompanyContact.email).filter(CompanyContact.company_id == c.id).all()}
    contacts = [
        ("SPOC", ct.get("spoc_name"), ct.get("spoc_email"), ct.get("spoc_phone"), ct.get("spoc_designation"), "decision_maker"),
        ("Signatory", ct.get("signatory_name"), ct.get("signatory_email"), None, ct.get("signatory_designation"), "decision_maker"),
        ("Accounts", ct.get("accounts_name"), ct.get("accounts_email"), None, "Accounts", "gatekeeper"),
    ]
    for label, name, email, phone, title, role in contacts:
        if (name or email) and (email or "").lower() not in existing_emails:
            db.add(CompanyContact(company_id=c.id, name=name, full_name=name, email=email, phone=phone,
                                  title=title or label, designation=title or label, role_in_deal=role))
    for d in db.query(Document).filter(Document.entity_type == "vendor_registration", Document.entity_id == reg.id,
                                       Document.deleted_at.is_(None)).all():
        d.entity_type, d.entity_id = "company", c.id
    reg.status = "approved"; reg.company_id = c.id; reg.reviewed_by = current["id"]; reg.reviewed_at = _now(); reg.token_hash = None
    db.flush()

    agreement_sent = False
    if body.agreement_kind:
        try:
            from app.services.agreement_send import send_agreement
            actor = db.get(User, current["id"])
            send_agreement(db, vendor=c, kind=body.agreement_kind, actor=actor,
                           to_email=ct.get("signatory_email") or c.spoc_email)
            agreement_sent = True
        except Exception:
            log.exception("agreement send failed for %s", c.id)
    _notify_vendor(db, reg, "vendor_registration_approved",
                   subject="You're registered as an Acme vendor",
                   heading="Welcome aboard",
                   lead=("Your vendor profile is approved. " +
                         ("The agreement is on its way to your authorised signatory — once it's signed, requirements start flowing."
                          if agreement_sent else "We'll be in touch with the agreement and the first requirements shortly.")),
                   note=body.notes, current=current, cta_url=None, cta_label="", tone="success")
    db.commit()
    return {**_out(db, reg), "agreement_sent": agreement_sent, "company_name": c.name, "merged": merged}


# ── Public ──────────────────────────────────────────────────────────────────

def _load(db: Session, t: str, allow_expired: bool = False) -> VendorRegistration:
    if not t or len(t) < 20:
        raise HTTPException(status_code=404, detail="This link is not valid")
    reg = db.query(VendorRegistration).filter(VendorRegistration.token_hash == hash_token(t)).first()
    if not reg:
        raise HTTPException(status_code=404, detail="This link is not valid")
    if reg.status in ("approved", "declined", "withdrawn"):
        raise HTTPException(status_code=410, detail={"state": reg.status})
    if not allow_expired and reg.expires_at and reg.expires_at < _now():
        raise HTTPException(status_code=410, detail={"state": "expired", "expires_at": reg.expires_at.isoformat()})
    return reg


@public_router.get("")
def public_view(t: str = Query(...), db: Session = Depends(get_db)):
    try:
        reg = _load(db, t)
    except HTTPException as e:
        if e.status_code == 410:
            reg = db.query(VendorRegistration).filter(VendorRegistration.token_hash == hash_token(t)).first()
            return {"state": (e.detail or {}).get("state") if isinstance(e.detail, dict) else "closed",
                    "expires_at": reg.expires_at.isoformat() if reg and reg.expires_at else None,
                    "company_hint": reg.company_hint if reg else None}
        raise
    inviter = db.get(User, reg.invited_by) if reg.invited_by else None
    return {
        "state": reg.status, "expires_at": reg.expires_at.isoformat() if reg.expires_at else None,
        "expires_label": _ist(reg.expires_at),
        "invited_by_name": inviter.name if inviter else "Acme Software",
        "contact_name": reg.contact_name, "contact_email": reg.contact_email, "company_hint": reg.company_hint,
        "invite_note": reg.invite_note, "review_note": reg.review_note if reg.status == "changes_requested" else None,
        "payload": reg.payload or {}, "documents": _docs(db, reg.id), "missing": _missing(reg, _docs(db, reg.id)),
        "submitted_at": reg.submitted_at.isoformat() if reg.submitted_at else None,
    }


@public_router.put("")
def public_save(body: PayloadPatch, t: str = Query(...), db: Session = Depends(get_db)):
    """Autosave — every field lands as it's typed; the link is the session."""
    reg = _load(db, t)
    if reg.status == "submitted":
        raise HTTPException(status_code=409, detail="Already submitted — Acme is reviewing it")
    merged = dict(reg.payload or {})
    for sec, vals in (body.payload or {}).items():
        if isinstance(vals, dict):
            merged[sec] = {**(merged.get(sec) or {}), **vals}
        else:
            merged[sec] = vals
    reg.payload = merged; reg.last_saved_at = _now()
    db.commit()
    return {"saved_at": reg.last_saved_at.isoformat(), "missing": _missing(reg, _docs(db, reg.id))}


@public_router.post("/documents")
def public_upload(t: str = Query(...), file: UploadFile = File(...), doc_type: str = Form("other"), db: Session = Depends(get_db)):
    reg = _load(db, t)
    if reg.status == "submitted":
        raise HTTPException(status_code=409, detail="Already submitted")
    blob = file.file.read()
    if not blob:
        raise HTTPException(status_code=400, detail="That file is empty")
    if len(blob) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Keep files under 15 MB")
    dt = doc_type if doc_type in DOC_TYPES else "other"
    filename = file.filename or f"{dt}.pdf"
    key = s3svc.make_key("vendor_registration", reg.id, filename)
    try:
        s3svc.put_object_bytes(key, blob, file.content_type)
    except Exception:
        raise HTTPException(status_code=500, detail="Could not store the file")
    # One file per required type: a re-upload replaces (soft) the earlier one.
    if dt in REQUIRED_DOCS:
        for old in db.query(Document).filter(Document.entity_type == "vendor_registration", Document.entity_id == reg.id,
                                             Document.doc_type == dt, Document.deleted_at.is_(None)).all():
            old.deleted_at = func.now()
    d = Document(entity_type="vendor_registration", entity_id=reg.id, name=filename, s3_key=key,
                 content_type=file.content_type or "application/octet-stream", size_bytes=len(blob), doc_type=dt)
    db.add(d); reg.last_saved_at = _now(); db.commit()
    return {"id": d.id, "name": d.name, "doc_type": d.doc_type, "size_bytes": d.size_bytes, "missing": _missing(reg, _docs(db, reg.id))}


@public_router.delete("/documents/{doc_id}")
def public_delete_doc(doc_id: str, t: str = Query(...), db: Session = Depends(get_db)):
    reg = _load(db, t)
    d = db.query(Document).filter(Document.id == doc_id, Document.entity_type == "vendor_registration",
                                  Document.entity_id == reg.id, Document.deleted_at.is_(None)).first()
    if d:
        d.deleted_at = func.now(); db.commit()
    return {"ok": True, "missing": _missing(reg, _docs(db, reg.id))}


@public_router.post("/submit")
def public_submit(t: str = Query(...), db: Session = Depends(get_db)):
    reg = _load(db, t)
    if reg.status == "submitted":
        return {"ok": True, "already": True}
    missing = _missing(reg, _docs(db, reg.id))
    if missing:
        raise HTTPException(status_code=400, detail={"missing": missing})
    reg.status = "submitted"; reg.submitted_at = _now()
    db.flush()
    company = (reg.payload.get("company") or {}).get("legal_name") or reg.company_hint or reg.contact_email
    _notify_team(db, reg, "vendor_registration_submitted",
                 title=f"{company} submitted their vendor registration",
                 body=f"{reg.contact_name or reg.contact_email} · review and approve from Vendors → Registrations.")
    db.commit()
    return {"ok": True}


@public_router.post("/new-link")
def public_new_link(t: str = Query(...), db: Session = Depends(get_db)):
    """The expired page's one button: tell the inviter, who re-invites from their side."""
    reg = db.query(VendorRegistration).filter(VendorRegistration.token_hash == hash_token(t)).first()
    if not reg or reg.status in ("approved", "declined", "withdrawn"):
        raise HTTPException(status_code=404, detail="This link is not valid")
    from app.services.notifications import notify
    if reg.invited_by:
        notify(db, user_ids=[], actor_id=None, kind="vendor_registration_submitted",
               title=f"{reg.contact_name or reg.contact_email} needs a new registration link",
               body=f"Their link expired {_ist(reg.expires_at)}. Resend from Vendors → Registrations.",
               entity_type="vendor_registration", entity_id=reg.id, also_email=True,
               email_link_path=f"/admin/vendors/registrations?open={reg.id}",
               party_targets={"inviter": [reg.invited_by]},
               email_context={"company": reg.company_hint or reg.contact_email, "contact": reg.contact_name or reg.contact_email},
               email_dedupe_key=f"vendor-reg-newlink:{reg.id}:{_now().date().isoformat()}", bd_copy=False)
        db.commit()
    return {"ok": True}
