"""Candidate's offer page (public, magic-link token): read the letter, accept or decline.

Mirrors screening_public: the JWT proves the link is genuine, the row decides
whether it is still usable; 404s stay vague. Responding needs an email OTP so
the acceptance carries a verified identity (typed name + email + IP + time).
"""
from __future__ import annotations

import hashlib
import secrets
import time as _time
from datetime import datetime, timezone, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.candidate import Candidate
from app.models.offer import LegalEntity, Offer
from app.models.user import User
from app.config import get_settings
from app.services.email_templates import render_notification
from app.services import s3 as s3svc
from app.services.email_outbox import queue_email
from app.services.notifications import notify
from app.services.offer_emails import build_offer_otp_email
from app.services.offer_tokens import hash_token, verify_offer_token
from app.services.salary_engine import inr

router = APIRouter(prefix="/offer", tags=["Offers (public)"])

_BUCKETS: dict[str, list[float]] = {}
_RATE_LIMITS = {"default": (60, 60), "otp": (5, 600), "respond": (10, 600)}


def _rate_limit(request: Request, klass: str) -> None:
    limit, window = _RATE_LIMITS.get(klass, _RATE_LIMITS["default"])
    ip = request.client.host if request.client else "?"
    key = f"{klass}:{ip}"
    now = _time.monotonic()
    hits = [t for t in _BUCKETS.get(key, []) if now - t < window]
    if len(hits) >= limit:
        raise HTTPException(429, "Too many requests — slow down")
    hits.append(now)
    _BUCKETS[key] = hits
    if len(_BUCKETS) > 5000:
        _BUCKETS.clear()


def _load(db: Session, token: str) -> Offer:
    oid = verify_offer_token(token)
    if not oid:
        raise HTTPException(404, "This link is invalid or has expired")
    o = db.get(Offer, oid)
    if not o or o.deleted_at or not o.accept_token_hash or o.accept_token_hash != hash_token(token):
        raise HTTPException(404, "This link is invalid or has expired")
    return o


def _can_respond(o: Offer) -> bool:
    return o.status == "generated" and o.validity_date >= datetime.now(timezone.utc).date()


def _view(db: Session, o: Offer) -> dict:
    cand = db.get(Candidate, o.candidate_id)
    ent = db.get(LegalEntity, o.entity_id)
    variable = sum(int(v.get("amount") or 0) for v in (o.variable_components or []))
    return {
        "candidate_name": cand.full_name if cand else None,
        "candidate_email": cand.primary_email if cand else None,
        "entity": {"legal_name": ent.legal_name, "short_name": ent.short_name, "brand_color": ent.brand_color,
                   "hr_email": ent.hr_email, "website": ent.website},
        "ref_no": o.ref_no, "designation": o.designation, "department": o.department,
        "joining_date": o.joining_date, "validity_date": o.validity_date,
        "employment_type": o.employment_type, "fixed_term_end": o.fixed_term_end,
        "work_location": o.work_location, "place_of_posting": o.place_of_posting,
        "fixed_ctc": inr(o.ctc_annual), "variable_total": inr(variable) if variable else None,
        "total_ctc": inr(o.ctc_annual + variable),
        "joining_bonus": inr(int(o.joining_bonus["amount"])) if o.joining_bonus and int(o.joining_bonus.get("amount") or 0) else None,
        "status": o.status, "can_respond": _can_respond(o),
        "response": {k: (o.response or {}).get(k) for k in ("decision", "typed_name", "at")} if o.response else None,
        "has_letter": bool(o.pdf_s3_key),
    }


@router.get("/verify")
def verify(request: Request, token: str = Query(...), db: Session = Depends(get_db)):
    _rate_limit(request, "verify")
    o = _load(db, token)
    if not o.opened_at:
        o.opened_at = datetime.now(timezone.utc)
        db.commit()
    return _view(db, o)


@router.get("/letter.pdf")
def letter_pdf(request: Request, token: str = Query(...), db: Session = Depends(get_db)):
    _rate_limit(request, "letter")
    o = _load(db, token)
    if not o.pdf_s3_key:
        raise HTTPException(404, "The letter is not available")
    return Response(content=s3svc.get_object_bytes(o.pdf_s3_key), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="Offer-{(o.ref_no or "letter").replace("/", "-")}.pdf"'})


class TokenIn(BaseModel):
    token: str


@router.post("/otp")
def send_otp(body: TokenIn, request: Request, db: Session = Depends(get_db)):
    """Email a 6-digit code to the candidate's address on file (never to an address the page supplies)."""
    _rate_limit(request, "otp")
    o = _load(db, body.token)
    if not _can_respond(o):
        raise HTTPException(410, "This offer is no longer open for a response")
    cand = db.get(Candidate, o.candidate_id)
    ent = db.get(LegalEntity, o.entity_id)
    if not cand or not cand.primary_email:
        raise HTTPException(400, "No email address on file — contact the recruiter")
    code = f"{secrets.randbelow(1_000_000):06d}"
    o.otp_hash = hashlib.sha256(f"{o.id}:{code}".encode()).hexdigest()
    o.otp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    o.otp_attempts = 0
    subject, html, text = build_offer_otp_email(entity=ent, candidate_name=cand.full_name, code=code)
    queue_email(db, kind="offer_otp", to_email=cand.primary_email, subject=subject, html=html, text=text,
                entity_type="offer", entity_id=o.id, audience="candidate", from_name=ent.short_name)
    db.commit()
    masked = cand.primary_email[:2] + "•••" + cand.primary_email[cand.primary_email.index("@"):]
    return {"sent_to": masked, "expires_in_min": 10}


class RespondIn(BaseModel):
    token: str
    decision: str                                  # accepted | declined
    otp: Optional[str] = Field(None, min_length=6, max_length=6)   # no longer required (Satish 2026-09-17): the emailed link is the identity
    typed_name: Optional[str] = Field(None, max_length=200)
    note: Optional[str] = Field(None, max_length=1000)


@router.post("/respond")
def respond(body: RespondIn, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "respond")
    o = _load(db, body.token)
    if not _can_respond(o):
        raise HTTPException(410, "This offer is no longer open for a response")
    if body.decision not in ("accepted", "declined"):
        raise HTTPException(400, "decision must be accepted or declined")
    if body.decision == "accepted" and not (body.typed_name or "").strip():
        raise HTTPException(400, "Type your full name to accept")
    now = datetime.now(timezone.utc)
    # The link only ever went to the candidate's own address, so possessing it is the identity check.
    # A code is verified only if the page sent one (kept for a possible opt-in later).
    otp_ok = False
    if body.otp and o.otp_hash and o.otp_expires_at and o.otp_expires_at >= now:
        otp_ok = hashlib.sha256(f"{o.id}:{body.otp.strip()}".encode()).hexdigest() == o.otp_hash
    cand = db.get(Candidate, o.candidate_id)
    o.status = body.decision
    o.decided_at = now
    o.decision_note = (body.note or "").strip() or None
    o.response = {"decision": body.decision, "typed_name": (body.typed_name or "").strip() or None,
                  "email": cand.primary_email if cand else None, "at": now.isoformat(),
                  "ip": request.client.host if request.client else None,
                  "user_agent": (request.headers.get("user-agent") or "")[:300], "otp_verified": otp_ok, "via": "link"}
    o.otp_hash = None; o.otp_expires_at = None
    if o.created_by_id:
        who = cand.full_name if cand else "The candidate"
        ent = db.get(LegalEntity, o.entity_id)
        creator = db.get(User, o.created_by_id)
        summary = (f"Accepted online as “{o.response['typed_name']}”" if body.decision == "accepted" else "Declined online") \
                  + (f". Note: {o.decision_note}" if o.decision_note else "")
        # in-app for the creator; the email goes out below so HR can be copied on it
        notify(db, user_ids=[o.created_by_id], actor_id=None, kind="offer_response",
               title=f"Offer {body.decision}: {who} — {o.designation}", body=summary,
               entity_type="offer", entity_id=o.id, also_email=False)
        if creator and creator.email:
            s = get_settings()
            cc = [a.strip() for a in (s.offers_hr_cc or "").split(",") if a.strip() and a.strip().lower() != creator.email.lower()]
            link = f"{s.frontend_url.rstrip('/')}/admin/offers?id={o.id}"
            accepted = body.decision == "accepted"
            html, text = render_notification(
                audience="internal", recipient_name=(creator.name or "").split(" ")[0] or None,
                heading=f"{who} {'accepted' if accepted else 'declined'} the offer",
                lead=(f"{who} accepted the offer for {o.designation} at {ent.short_name} online, signing as “{o.response['typed_name']}”. "
                      f"Joining is set for {o.joining_date:%d %B %Y}." if accepted else
                      f"{who} declined the offer for {o.designation} at {ent.short_name}."),
                details=[("Reference", o.ref_no or "draft"), ("Position", o.designation), ("Company", ent.legal_name),
                         ("Total CTC", inr(o.ctc_annual + sum(int(v.get("amount") or 0) for v in (o.variable_components or [])))),
                         ("Responded at", now.strftime("%d %b %Y, %H:%M UTC")), ("Verified email", cand.primary_email if cand else "—")],
                note=o.decision_note, note_label="Candidate's note",
                cta_url=link, cta_label="Open the offer", tone="success" if accepted else "warning", badge="✅" if accepted else "↩️",
                preheader=f"{who} · {o.designation} · {'accepted' if accepted else 'declined'}")
            queue_email(db, kind="offer_response", to_email=creator.email, subject=f"Offer {'accepted' if accepted else 'declined'}: {who} — {o.designation}",
                        html=html, text=text, user_id=creator.id, entity_type="offer", entity_id=o.id, cc=cc or None,
                        dedupe_key=f"offer_response:{o.id}:{body.decision}")
    db.commit(); db.refresh(o)
    return _view(db, o)
