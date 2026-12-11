"""Employee's letter page (public, magic-link token): read the appointment or increment letter and acknowledge it.

Same shape as offers_public: JWT proves the link, the row decides. The link only ever went to the employee's own
address, so possessing it is the identity check — no email code (Satish, 2026-09-17). Acknowledging an increment
with a new designation updates the employee record.
"""
from __future__ import annotations

import time as _time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.letter import Letter
from app.models.offer import LegalEntity
from app.models.org import Designation
from app.models.user import User
from app.services import s3 as s3svc
from app.services.email_outbox import queue_email
from app.services.notifications import notify
from app.services.offer_tokens import hash_token, verify_letter_token
from app.services.salary_engine import inr

router = APIRouter(prefix="/letter", tags=["Letters (public)"])
_BUCKETS: dict[str, list[float]] = {}
_RATE_LIMITS = {"default": (60, 60), "respond": (10, 600)}
WORD = {"appointment": "appointment letter", "increment": "compensation revision letter"}


def _rate_limit(request: Request, klass: str) -> None:
    limit, window = _RATE_LIMITS.get(klass, _RATE_LIMITS["default"])
    key = f"{klass}:{request.client.host if request.client else '?'}"
    now = _time.monotonic()
    hits = [t for t in _BUCKETS.get(key, []) if now - t < window]
    if len(hits) >= limit:
        raise HTTPException(429, "Too many requests — slow down")
    hits.append(now); _BUCKETS[key] = hits
    if len(_BUCKETS) > 5000:
        _BUCKETS.clear()


def _load(db: Session, token: str) -> Letter:
    lid = verify_letter_token(token)
    if not lid:
        raise HTTPException(404, "This link is invalid or has expired")
    l = db.get(Letter, lid)
    if not l or l.deleted_at or not l.ack_token_hash or l.ack_token_hash != hash_token(token):
        raise HTTPException(404, "This link is invalid or has expired")
    return l


def _view(db: Session, l: Letter) -> dict:
    ent = db.get(LegalEntity, l.entity_id)
    p = l.payload or {}
    variable = sum(int(v.get("amount") or 0) for v in (p.get("variable_components") or []))
    return {
        "kind": l.kind, "word": WORD.get(l.kind, "letter"), "ref_no": l.ref_no, "subject_name": l.subject_name, "subject_email": l.subject_email,
        "entity": {"legal_name": ent.legal_name, "short_name": ent.short_name, "brand_color": ent.brand_color, "hr_email": ent.hr_email, "website": ent.website},
        "designation": p.get("new_designation") or p.get("designation") or p.get("current_designation"),
        "effective_date": p.get("joining_date") if l.kind == "appointment" else p.get("effective_date"),
        "total_ctc": inr(int(p.get("ctc_annual") or 0) + variable) if p.get("ctc_annual") else None,
        "old_ctc": inr(int(p["old_ctc_annual"])) if l.kind == "increment" and p.get("old_ctc_annual") else None,
        "status": l.status, "can_respond": l.status == "generated" and not l.acknowledged_at,
        "response": {k: (l.ack_response or {}).get(k) for k in ("typed_name", "at")} if l.ack_response else None,
        "has_letter": bool(l.pdf_s3_key),
    }


@router.get("/verify")
def verify(request: Request, token: str = Query(...), db: Session = Depends(get_db)):
    _rate_limit(request, "verify")
    l = _load(db, token)
    if not l.opened_at:
        l.opened_at = datetime.now(timezone.utc); db.commit()
    return _view(db, l)


@router.get("/letter.pdf")
def letter_pdf(request: Request, token: str = Query(...), db: Session = Depends(get_db)):
    _rate_limit(request, "pdf")
    l = _load(db, token)
    if not l.pdf_s3_key:
        raise HTTPException(404, "The letter is not available")
    return Response(content=s3svc.get_object_bytes(l.pdf_s3_key), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{(l.ref_no or "letter").replace("/", "-")}.pdf"'})


class RespondIn(BaseModel):
    token: str
    typed_name: str = Field(min_length=2, max_length=200)
    otp: Optional[str] = None  # ignored — kept so an old page build cannot break


@router.post("/acknowledge")
def acknowledge(body: RespondIn, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "respond")
    l = _load(db, body.token)
    if not (l.status == "generated" and not l.acknowledged_at):
        raise HTTPException(410, "This letter has already been acknowledged")
    now = datetime.now(timezone.utc)
    l.acknowledged_at = now
    l.ack_response = {"typed_name": body.typed_name.strip(), "email": l.subject_email, "at": now.isoformat(),
                      "ip": request.client.host if request.client else None, "user_agent": (request.headers.get("user-agent") or "")[:300], "otp_verified": False, "via": "link"}
    l.otp_hash = None; l.otp_expires_at = None
    # an acknowledged increment with a new title updates the employee record (designation history = the letters themselves)
    p = l.payload or {}
    if l.kind == "increment" and p.get("new_designation") and l.subject_user_id:
        u = db.get(User, l.subject_user_id)
        if u:
            u.designation = p["new_designation"]
            d = db.query(Designation).filter(Designation.name == p["new_designation"]).first()
            if d:
                u.designation_id = d.id
    if l.created_by_id:
        notify(db, user_ids=[l.created_by_id], actor_id=None, kind="letter_acknowledged",
               title=f"{'Accepted' if l.kind == 'appointment' else 'Acknowledged'}: {l.kind} letter {l.ref_no} — {l.subject_name}",
               body=f"Signed online as “{l.ack_response['typed_name']}”.", entity_type="letter", entity_id=l.id,
               also_email=True, email_link_path=f"/admin/letters?id={l.id}")
    db.commit(); db.refresh(l)
    return _view(db, l)
