"""HR letters after the offer — appointment, increment, relieving, experience.

Same access gate as offers (compensation data). Flow per letter: draft → preview
(body overlay, nothing stored) → generate (ref no, PDF in S3, compensation record
for pay letters). Candidate/employee mail stays a manual action (not built here).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func as safunc, or_
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.database import get_db
from app.models.candidate import Candidate
from app.models.letter import CompensationRecord, Letter
from app.models.offer import LegalEntity, Offer, SalaryTemplate
from app.models.user import User
from app.services import s3 as s3svc
from app.services.letters import KINDS, PAY_KINDS, REF_PREFIX, build_context, render_letter_pdf, variables_of
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.offer_emails import entity_brand
from app.services import approvals
from app.services.offer_tokens import make_letter_token
from app.config import get_settings
from datetime import timedelta
from datetime import date as _date  # noqa: F401
from app.services.salary_engine import compute, rows_from_snapshot, rows_from_template, snapshot_rows

router = APIRouter(prefix="/letters", tags=["HR letters"])


class SubjectIn(BaseModel):
    user_id: Optional[str] = None
    candidate_id: Optional[str] = None
    name: Optional[str] = None
    email: Optional[str] = None


class LetterIn(BaseModel):
    kind: str
    entity_id: str
    subject: SubjectIn
    employee_code: Optional[str] = Field(None, max_length=40)
    offer_id: Optional[str] = None
    letter_date: Optional[date] = None
    payload: dict = {}


class LetterPatch(BaseModel):
    entity_id: Optional[str] = None
    subject: Optional[SubjectIn] = None
    employee_code: Optional[str] = None
    letter_date: Optional[date] = None
    payload: Optional[dict] = None


def _load(db: Session, letter_id: str) -> Letter:
    l = db.get(Letter, letter_id)
    if not l or l.deleted_at:
        raise HTTPException(404, "Letter not found")
    return l


def _template_rows(db: Session, l: Letter, ent: LegalEntity):
    """Rows for the annexure: the letter's frozen snapshot, else the payload's template, else the entity default."""
    if l.template_snapshot and not (l.payload or {}).get("template_id"):
        return rows_from_snapshot(l.template_snapshot)
    tid = (l.payload or {}).get("template_id")
    tpl = db.get(SalaryTemplate, tid) if tid else None
    if not tpl or tpl.entity_id != ent.id:
        tpl = (db.query(SalaryTemplate).filter(SalaryTemplate.entity_id == ent.id, SalaryTemplate.active.is_(True))
               .order_by(SalaryTemplate.is_default.desc(), SalaryTemplate.created_at).first())
    if not tpl:
        raise HTTPException(400, f"{ent.short_name} has no salary template")
    rows = rows_from_template(tpl)
    l.template_snapshot = snapshot_rows(rows)
    return rows


def _annexure(db: Session, l: Letter, ent: LegalEntity) -> Optional[dict]:
    if l.kind not in PAY_KINDS:
        return None
    ctc = int((l.payload or {}).get("ctc_annual") or 0)
    if ctc < 1:
        return None
    return compute(_template_rows(db, l, ent), ctc, epf=bool((l.payload or {}).get("epf", True)))


def _apply(db: Session, l: Letter, data: dict) -> None:
    if data.get("entity_id") and data["entity_id"] != l.entity_id:
        ent = db.get(LegalEntity, data["entity_id"])
        if not ent or not ent.active:
            raise HTTPException(404, "Entity not found")
        l.entity_id = ent.id; l.template_snapshot = None
    if data.get("subject") is not None:
        _set_subject(db, l, SubjectIn(**data["subject"]) if isinstance(data["subject"], dict) else data["subject"])
    for k in ("employee_code", "letter_date"):
        if k in data:
            setattr(l, k, data[k])
    if data.get("payload") is not None:
        p = dict(data["payload"])
        if l.kind == "increment" and p.get("new_ctc_annual") is not None:
            p["ctc_annual"] = p["new_ctc_annual"]
        if p.get("template_id") != (l.payload or {}).get("template_id"):
            l.template_snapshot = None
        l.payload = p
    ent = db.get(LegalEntity, l.entity_id)
    l.annexure = _annexure(db, l, ent)


def _set_subject(db: Session, l: Letter, s: SubjectIn) -> None:
    if s.user_id:
        u = db.get(User, s.user_id)
        if not u:
            raise HTTPException(404, "Employee not found")
        l.subject_user_id, l.subject_candidate_id = u.id, None
        l.subject_name, l.subject_email = s.name or u.name, s.email or u.email
    elif s.candidate_id:
        c = db.get(Candidate, s.candidate_id)
        if not c or c.deleted_at:
            raise HTTPException(404, "Candidate not found")
        l.subject_user_id, l.subject_candidate_id = None, c.id
        l.subject_name, l.subject_email = s.name or c.full_name, s.email or c.primary_email
    else:
        if not (s.name or "").strip():
            raise HTTPException(400, "Pick an employee or candidate, or type a name")
        l.subject_user_id = l.subject_candidate_id = None
        l.subject_name, l.subject_email = s.name.strip(), (s.email or "").strip() or None


def _out(db: Session, l: Letter) -> dict:
    ent = db.get(LegalEntity, l.entity_id)
    by = db.get(User, l.created_by_id) if l.created_by_id else None
    d = {c.name: getattr(l, c.name) for c in Letter.__table__.columns if c.name not in ("template_snapshot", "ack_token_hash", "otp_hash", "otp_expires_at", "otp_attempts")}
    p = l.payload or {}
    offer = db.get(Offer, l.offer_id) if l.offer_id else None
    d.update({"entity_code": ent.code if ent else None, "entity_name": ent.short_name if ent else None,
              "created_by_name": by.name if by else None, "offer_ref": offer.ref_no if offer else None,
              "approved_by_name": (db.get(User, l.approved_by_id).name if l.approved_by_id and db.get(User, l.approved_by_id) else None),
              "headline": _headline(l), "variable_annual": sum(v["amount"] for v in variables_of(p)),
              "total_ctc_annual": (int(p.get("ctc_annual") or 0) + sum(v["amount"] for v in variables_of(p))) if l.kind in PAY_KINDS else None})
    return d


def _headline(l: Letter) -> str:
    p = l.payload or {}
    if l.kind == "appointment":
        return f"{p.get('designation') or '—'} · joining {p.get('joining_date') or '—'}"
    if l.kind == "increment":
        return f"{p.get('current_designation') or '—'}{' → ' + p['new_designation'] if p.get('new_designation') else ''} · effective {p.get('effective_date') or '—'}"
    if l.kind == "relieving":
        return f"{p.get('designation') or '—'} · last day {p.get('last_working_day') or '—'}"
    if l.kind == "relocation_consent":
        return f"{p.get('designation') or '—'} · deployment and relocation across India"
    return f"{p.get('designation') or '—'} · {p.get('joining_date') or '—'} to {p.get('last_working_day') or '—'}"


def _latest_comp(db: Session, *, user_id: Optional[str], candidate_id: Optional[str]) -> Optional[CompensationRecord]:
    q = db.query(CompensationRecord)
    if user_id:
        q = q.filter(CompensationRecord.subject_user_id == user_id)
    elif candidate_id:
        q = q.filter(CompensationRecord.subject_candidate_id == candidate_id)
    else:
        return None
    return q.order_by(CompensationRecord.effective_date.desc(), CompensationRecord.created_at.desc()).first()


# ── people picker ─────────────────────────────────────────────────────────────
@router.get("/employees")
def employees(q: Optional[str] = None, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """Active and recently exited employees for the subject picker (name, designation, dates)."""
    query = db.query(User).filter(User.password_hash.isnot(None))
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(or_(User.name.ilike(like), User.email.ilike(like)))
    rows = query.order_by(User.active.desc(), User.name).limit(30).all()
    return [{"id": u.id, "name": u.name, "email": u.email, "designation": u.designation, "department": u.department,
             "hire_date": u.hire_date, "exit_date": u.exit_date, "active": u.active} for u in rows]


# ── prefill ────────────────────────────────────────────────────────────────────
@router.get("/next-employee-code")
def next_code(current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """What the next appointment letter will print as Employee ID if HR leaves the field blank."""
    from app.services.employee_codes import peek_employee_code
    return {"code": peek_employee_code(db)}


@router.get("/prefill")
def prefill(kind: str, offer_id: Optional[str] = None, user_id: Optional[str] = None, candidate_id: Optional[str] = None,
            current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """Defaults for a new letter: from the accepted offer (appointment), or from the
    employee record + latest compensation record (increment / relieving / experience)."""
    if kind not in KINDS:
        raise HTTPException(400, "Unknown letter kind")
    out: dict[str, Any] = {"kind": kind, "subject": {}, "payload": {}, "entity_id": None, "employee_code": None}
    if offer_id:
        o = db.get(Offer, offer_id)
        if not o or o.deleted_at:
            raise HTTPException(404, "Offer not found")
        cand = db.get(Candidate, o.candidate_id)
        out["entity_id"] = o.entity_id; out["offer_id"] = o.id
        out["offer"] = {"id": o.id, "ref_no": o.ref_no, "status": o.status, "decided_at": o.decided_at, "candidate_name": cand.full_name if cand else None}
        # a person hired through us once already carries a code on an earlier letter (a re-hire, a corrected copy)
        prior = (db.query(Letter.employee_code).filter(Letter.deleted_at.is_(None), Letter.subject_candidate_id == o.candidate_id, Letter.employee_code.isnot(None), Letter.employee_code != "")
                 .order_by(Letter.generated_at.desc().nullslast()).limit(1).scalar())
        out["employee_code"] = prior
        out["subject"] = {"candidate_id": o.candidate_id, "name": cand.full_name if cand else None, "email": cand.primary_email if cand else None}
        out["payload"] = {"designation": o.designation, "department": o.department, "reporting_manager": o.reporting_manager,
                          "work_location": o.work_location, "place_of_posting": o.place_of_posting, "employment_type": o.employment_type,
                          "fixed_term_end": o.fixed_term_end, "joining_date": o.joining_date, "probation_months": o.probation_months,
                          "notice_probation_days": o.notice_probation_days, "notice_days": o.notice_days, "ctc_annual": o.ctc_annual,
                          "epf": o.epf, "variable_components": o.variable_components or [], "template_id": o.template_id}
        if kind == "appointment":
            # particulars for the Employment Agreement (Annexure A): whatever the offer already holds, else the candidate's phone
            agr = {k: v for k, v in (o.agreement or {}).items() if v not in (None, "")}
            if not agr.get("phone") and cand and cand.primary_phone:
                agr["phone"] = cand.primary_phone
            out["payload"].update(agr)
        out["template_snapshot"] = o.template_snapshot
        return out
    u = db.get(User, user_id) if user_id else None
    c = db.get(Candidate, candidate_id) if candidate_id else None
    if u:
        out["subject"] = {"user_id": u.id, "name": u.name, "email": u.email}
        out["employee_code"] = u.employee_code
        out["payload"] = {"designation": u.designation, "current_designation": u.designation, "department": u.department,
                          "joining_date": u.hire_date, "last_working_day": u.exit_date}
        if kind == "appointment":
            out["payload"].update({"phone": u.phone, "date_of_birth": u.date_of_birth})
    elif c:
        out["subject"] = {"candidate_id": c.id, "name": c.full_name, "email": c.primary_email}
    if not out["employee_code"] and (user_id or candidate_id):
        # the code printed on an earlier letter for the same person (the appointment letter assigns it)
        lq = db.query(Letter.employee_code).filter(Letter.deleted_at.is_(None), Letter.employee_code.isnot(None), Letter.employee_code != "")
        lq = lq.filter(Letter.subject_user_id == user_id) if user_id else lq.filter(Letter.subject_candidate_id == candidate_id)
        out["employee_code"] = lq.order_by(Letter.generated_at.desc().nullslast()).limit(1).scalar()
    comp = _latest_comp(db, user_id=user_id, candidate_id=candidate_id)
    if comp:
        out["entity_id"] = comp.entity_id
        out["compensation"] = {"effective_date": comp.effective_date, "ctc_annual": comp.ctc_annual, "variable_annual": comp.variable_annual,
                               "designation": comp.designation, "source_kind": comp.source_kind}
        out["payload"].update({"old_ctc_annual": comp.ctc_annual, "epf": comp.epf, "current_designation": comp.designation or out["payload"].get("current_designation")})
        if kind in ("relieving", "experience") and not out["payload"].get("designation"):
            out["payload"]["designation"] = comp.designation
    if kind == "experience" and not out["payload"].get("role_summary"):
        from app.models.deployment import Deployment
        cand_id = candidate_id or (db.query(Candidate.id).filter(Candidate.user_id == user_id).scalar() if user_id else None)
        if cand_id:
            deps = (db.query(Deployment).filter(Deployment.candidate_id == cand_id, Deployment.deleted_at.is_(None), Deployment.status != "pending")
                    .order_by(Deployment.billing_start.asc().nullslast()).all())
            # an extension chain is several rows with the same role — read it as one period
            merged: list[dict] = []
            for dp in deps:
                if merged and merged[-1]["role"] == dp.role and dp.billing_start and merged[-1]["end"] and (dp.billing_start - merged[-1]["end"]).days <= 31:
                    merged[-1]["end"] = max(merged[-1]["end"], dp.billing_end) if dp.billing_end else merged[-1]["end"]
                else:
                    merged.append({"role": dp.role, "start": dp.billing_start, "end": dp.billing_end})
            lines = []
            for m in merged:
                span = " to ".join(x.strftime("%b %Y") for x in (m["start"], m["end"]) if x) or None
                lines.append(f"{'deployed as ' + m['role'] if m['role'] else 'deployed'} on a client engagement{f' from {span}' if span else ''}")
            if lines:
                first = (out["subject"].get("name") or "").split(" ")[0] or "They"
                out["payload"]["role_summary"] = f"During this period {first} was " + "; ".join(lines) + ". Client names are shared on request with the client's consent."
    # accepted offer for this person → joining facts for relieving/experience
    if kind in ("relieving", "experience"):
        oq = db.query(Offer).filter(Offer.status == "accepted", Offer.deleted_at.is_(None))
        if c:
            o = oq.filter(Offer.candidate_id == c.id).order_by(Offer.joining_date.desc()).first()
            if o:
                out["payload"].setdefault("joining_date", o.joining_date); out["payload"].setdefault("designation", o.designation)
                out["entity_id"] = out["entity_id"] or o.entity_id
    return out


# ── CRUD ───────────────────────────────────────────────────────────────────────
@router.get("")
def list_letters(kind: Optional[str] = None, subject_user_id: Optional[str] = None, subject_candidate_id: Optional[str] = None,
                 q: Optional[str] = None, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    query = db.query(Letter).filter(Letter.deleted_at.is_(None))
    if kind:
        query = query.filter(Letter.kind == kind)
    if subject_user_id:
        query = query.filter(Letter.subject_user_id == subject_user_id)
    if subject_candidate_id:
        query = query.filter(Letter.subject_candidate_id == subject_candidate_id)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(or_(Letter.subject_name.ilike(like), Letter.ref_no.ilike(like), Letter.subject_email.ilike(like)))
    return [_out(db, l) for l in query.order_by(Letter.created_at.desc()).limit(500).all()]


@router.get("/compensation")
def compensation(user_id: Optional[str] = None, candidate_id: Optional[str] = None,
                 current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    q = db.query(CompensationRecord)
    if user_id:
        q = q.filter(CompensationRecord.subject_user_id == user_id)
    elif candidate_id:
        q = q.filter(CompensationRecord.subject_candidate_id == candidate_id)
    else:
        return []
    return [{c.name: getattr(r, c.name) for c in CompensationRecord.__table__.columns if c.name not in ("annexure", "template_snapshot")}
            for r in q.order_by(CompensationRecord.effective_date.desc()).all()]


@router.post("", status_code=201)
def create_letter(body: LetterIn, current: dict = Depends(require("offers", "create")), db: Session = Depends(get_db)):
    if body.kind not in KINDS:
        raise HTTPException(400, "Unknown letter kind")
    ent = db.get(LegalEntity, body.entity_id)
    if not ent or not ent.active:
        raise HTTPException(404, "Entity not found")
    l = Letter(kind=body.kind, entity_id=ent.id, subject_name="", employee_code=body.employee_code, offer_id=body.offer_id,
               letter_date=body.letter_date, payload={}, created_by_id=current["id"])
    _set_subject(db, l, body.subject)
    if body.offer_id:
        o = db.get(Offer, body.offer_id)
        if o and o.template_snapshot:
            l.template_snapshot = o.template_snapshot
    db.add(l); db.flush()
    _apply(db, l, {"payload": body.payload})
    db.commit(); db.refresh(l)
    return _out(db, l)


@router.get("/{letter_id}")
def get_letter(letter_id: str, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    return _out(db, _load(db, letter_id))


@router.patch("/{letter_id}")
def patch_letter(letter_id: str, body: LetterPatch, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    l = _load(db, letter_id)
    if l.status == "generated":
        raise HTTPException(409, "This letter is issued — duplicate it to change anything")
    _apply(db, l, body.model_dump(exclude_unset=True))
    approvals.reset_on_edit(l, current)
    db.commit(); db.refresh(l)
    return _out(db, l)


class ApprovalIn(BaseModel):
    decision: str
    note: Optional[str] = Field(None, max_length=600)


@router.post("/{letter_id}/request-approval")
def request_letter_approval(letter_id: str, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    l = _load(db, letter_id)
    if l.status != "draft":
        raise HTTPException(409, "Only a draft can be sent for approval")
    approvals.request(db, l, current, kind="letter", title=f"{l.kind} letter for {l.subject_name}", link_path=f"/admin/letters?id={l.id}")
    db.commit(); db.refresh(l)
    return _out(db, l)


@router.post("/{letter_id}/approve")
def approve_letter(letter_id: str, body: ApprovalIn, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    l = _load(db, letter_id)
    approvals.decide(db, l, current, body.decision, body.note, kind="letter", title=f"{l.kind} letter for {l.subject_name}", link_path=f"/admin/letters?id={l.id}")
    db.commit(); db.refresh(l)
    return _out(db, l)


def _pdf(db: Session, l: Letter) -> bytes:
    ent = db.get(LegalEntity, l.entity_id)
    offer = db.get(Offer, l.offer_id) if l.offer_id else None
    from app.routers.offers import _components_by_code
    ctx = build_context(letter=l, entity=ent, annexure=l.annexure, offer_ref=offer.ref_no if offer else None, components=_components_by_code(db))
    return render_letter_pdf(l.kind, **ctx)


@router.post("/{letter_id}/preview.pdf")
def preview(letter_id: str, body: LetterPatch, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """The letter with the form's unsaved changes overlaid; nothing is stored. Issued letters preview as issued."""
    l = _load(db, letter_id)
    if l.status == "generated" and l.pdf_s3_key:
        return Response(content=s3svc.get_object_bytes(l.pdf_s3_key), media_type="application/pdf")
    if l.status != "generated":
        _apply(db, l, body.model_dump(exclude_unset=True))
    try:
        pdf = _pdf(db, l)
    finally:
        db.rollback()
    return Response(content=pdf, media_type="application/pdf", headers={"Content-Disposition": 'inline; filename="letter-preview.pdf"'})


def _next_ref(db: Session, l: Letter, ent: LegalEntity) -> str:
    prefix = f"{REF_PREFIX[l.kind]}/{ent.ref_prefix or ent.code}/{date.today().year}/"
    n = db.query(safunc.count(Letter.id)).filter(Letter.ref_no.like(prefix + "%")).scalar() or 0
    while True:
        ref = f"{prefix}{n + 1:03d}"
        if not db.query(Letter.id).filter(Letter.ref_no == ref).first():
            return ref
        n += 1


@router.post("/{letter_id}/generate")
def generate(letter_id: str, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    l = _load(db, letter_id)
    approvals.gate_generate(db, l, current)
    ent = db.get(LegalEntity, l.entity_id)
    if l.kind in PAY_KINDS:
        l.annexure = _annexure(db, l, ent)
        if not l.annexure:
            raise HTTPException(400, "Enter the CTC first")
        if l.annexure.get("warnings"):
            raise HTTPException(400, l.annexure["warnings"][0])
    if not l.ref_no:
        l.ref_no = _next_ref(db, l, ent)
    if not (l.employee_code or "").strip():
        # the appointment letter assigns the next code in the series; other letters reuse the person's code
        from app.services.employee_codes import next_employee_code
        subj_user = db.get(User, l.subject_user_id) if l.subject_user_id else None
        l.employee_code = (subj_user.employee_code if subj_user and subj_user.employee_code else None) or (next_employee_code(db) if l.kind == "appointment" else None)
    if l.employee_code and l.subject_user_id:
        subj_user = db.get(User, l.subject_user_id)
        if subj_user and not subj_user.employee_code and not db.query(User.id).filter(User.employee_code == l.employee_code, User.id != subj_user.id).first():
            subj_user.employee_code = l.employee_code
    l.letter_date = l.letter_date or date.today()
    l.generated_at = datetime.now(timezone.utc)
    pdf = _pdf(db, l)
    key = f"letters/{ent.code}/{l.id}/{l.ref_no.replace('/', '-')}.pdf"
    s3svc.put_object_bytes(key, pdf, "application/pdf")
    l.pdf_s3_key = key; l.status = "generated"
    if l.kind in PAY_KINDS:
        p = l.payload or {}
        eff = p.get("joining_date") if l.kind == "appointment" else p.get("effective_date")
        db.add(CompensationRecord(
            entity_id=ent.id, subject_user_id=l.subject_user_id, subject_candidate_id=l.subject_candidate_id, subject_name=l.subject_name,
            effective_date=date.fromisoformat(str(eff)[:10]) if eff else date.today(),
            designation=p.get("new_designation") or p.get("designation") or p.get("current_designation"),
            ctc_annual=int(p.get("ctc_annual") or 0), variable_annual=sum(v["amount"] for v in variables_of(p)), epf=bool(p.get("epf", True)),
            annexure=l.annexure, template_snapshot=l.template_snapshot, source_kind=l.kind, letter_id=l.id))
    db.commit(); db.refresh(l)
    return _out(db, l)


@router.get("/{letter_id}/download")
def download(letter_id: str, inline: bool = False, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    l = _load(db, letter_id)
    if not l.pdf_s3_key:
        raise HTTPException(404, "Generate the letter first")
    return Response(content=s3svc.get_object_bytes(l.pdf_s3_key), media_type="application/pdf",
                    headers={"Content-Disposition": f'{"inline" if inline else "attachment"}; filename="{(l.ref_no or "letter").replace("/", "-")}.pdf"'})


LETTER_WORDS = {"appointment": "appointment letter", "increment": "compensation revision letter", "relieving": "relieving letter", "experience": "experience certificate",
                "relocation_consent": "PAN India deployment and relocation consent"}
ACK_KINDS = ("appointment", "increment")   # the two that ask for a signature back


def _ack_link(l: Letter) -> str:
    """Deterministic re-mint: valid 60 days from first issue; a resend carries the same link."""
    exp = l.ack_token_expires_at or (datetime.now(timezone.utc) + timedelta(days=60))
    token, h = make_letter_token(l.id, exp)
    if l.ack_token_hash != h:
        l.ack_token_hash, l.ack_token_expires_at = h, exp
    return f"{get_settings().frontend_url.rstrip('/')}/letter?token={token}"


@router.get("/{letter_id}/ack-link")
def ack_link(letter_id: str, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    l = _load(db, letter_id)
    if l.status != "generated" or l.kind not in ACK_KINDS:
        raise HTTPException(409, "Only an issued appointment or increment letter has an acknowledgement link")
    link = _ack_link(l); db.commit()
    return {"link": link, "expires_at": l.ack_token_expires_at}


@router.post("/{letter_id}/send")
def send_letter(letter_id: str, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    """Email the issued letter to the person as a PDF — a manual action, never scheduled. Again = resend."""
    l = _load(db, letter_id)
    if l.status != "generated" or not l.pdf_s3_key:
        raise HTTPException(409, "Generate the letter first")
    if not l.subject_email:
        raise HTTPException(400, "No email address for this person — add one and save")
    ent = db.get(LegalEntity, l.entity_id)
    first = (l.subject_name or "").split(" ")[0] or None
    word = LETTER_WORDS[l.kind]
    link = _ack_link(l) if l.kind in ACK_KINDS else None
    html, text = render_notification(
        audience="candidate", recipient_name=first,
        heading=f"Your {word} from {ent.short_name}",
        lead=(f"Please find your {word} attached (ref. {l.ref_no}). "
              + ("You can accept it online with the button below, or sign and return a copy." if l.kind == "appointment" else
                 "You can acknowledge it online with the button below, or sign and return a copy." if l.kind == "increment" else
                 "Please sign it and return a copy to HR." if l.kind == "relocation_consent" else
                 "Keep it with your records; it is also sent from our official HR address so any verifier can rely on it.")),
        details=[("Reference", l.ref_no or ""), ("Company", ent.legal_name)],
        cta_url=link, cta_label=("Accept the appointment" if l.kind == "appointment" else "Acknowledge the letter") if link else "Open in Acme",
        preheader=f"{word.capitalize()} · {l.ref_no}", tone="info", badge="📄",
        sender_name=current.get("name"), sender_email=current.get("email"), brand=entity_brand(ent))
    cc = [ent.hr_email] if ent.hr_email and ent.hr_email.lower() != (current.get("email") or "").lower() else None
    queue_email(db, kind="letter_sent", to_email=l.subject_email, subject=f"Your {word} from {ent.short_name} — {l.ref_no}",
                html=html, text=text, entity_type="letter", entity_id=l.id, reply_to=current.get("email"), cc=cc,
                audience="candidate", from_name=ent.short_name,
                attachments=[{"name": f"{(l.ref_no or 'letter').replace('/', '-')}.pdf", "s3_key": l.pdf_s3_key, "content_type": "application/pdf"}])
    l.sent_at = datetime.now(timezone.utc); l.sent_to = l.subject_email
    db.commit(); db.refresh(l)
    return _out(db, l)


@router.post("/{letter_id}/duplicate", status_code=201)
def duplicate(letter_id: str, current: dict = Depends(require("offers", "create")), db: Session = Depends(get_db)):
    """A fresh draft with the same facts — the way to correct an issued letter."""
    src = _load(db, letter_id)
    l = Letter(kind=src.kind, entity_id=src.entity_id, subject_user_id=src.subject_user_id, subject_candidate_id=src.subject_candidate_id,
               subject_name=src.subject_name, subject_email=src.subject_email, employee_code=src.employee_code, offer_id=src.offer_id,
               payload=dict(src.payload or {}), template_snapshot=src.template_snapshot, created_by_id=current["id"])
    db.add(l); db.flush(); _apply(db, l, {}); db.commit(); db.refresh(l)
    return _out(db, l)


@router.delete("/{letter_id}", status_code=204)
def delete_letter(letter_id: str, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    l = _load(db, letter_id)
    if l.status == "generated":
        raise HTTPException(409, "Issued letters stay on file")
    l.deleted_at = datetime.now(timezone.utc); db.commit()
    return Response(status_code=204)
