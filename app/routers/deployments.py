"""Vendor deployments — who is working, until when, and under which SOW.

Step 6 created the deployment object and the selection trigger; this is the
surface that makes it usable. Without it, rows accumulate that nobody can see
or act on.

The SOW rules, which shape every endpoint here (Satish, 2026-08-29):
  - a FRESH SOW every time, never an edit of a signed one
  - an extension is a NEW deployment linked to its predecessor
  - SOW expiry IS the deployment end date
"""
import logging
from datetime import date, datetime, timezone

from pydantic import BaseModel
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, File, UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.config import get_settings
from app.database import get_db
from app.models.candidate import Candidate
from app.models.company import Company
from app.models.deployment import CHECKIN_HEALTH, Deployment, DeploymentCheckin, DEPLOYMENT_ORIGINS, DEPLOYMENT_STATUSES
from app.models.document import Document
from app.models.jd import JobDescription
from app.models.user import User
from app.schemas.vendor_share import (
    DeploymentOut, DeploymentUpdate, DeploymentFollowOn, CheckinCreate, CheckinOut)
from app.services import s3 as s3svc
from app.services.activity import log as log_activity
from app.services import sow_access
from app.services.deployments import chain_of, create_followon

router = APIRouter(prefix="/deployments", tags=["Deployments"])
log = logging.getLogger(__name__)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _sow_for(db: Session, deployment_id: str) -> Optional[Document]:
    """The SOW belonging to ONE deployment.

    Scoped by entity_id = the deployment, not the vendor: a vendor has many
    SOWs and each belongs to exactly one deployment.
    """
    return (
        db.query(Document)
        .filter(
            Document.entity_type == "deployment",
            Document.entity_id == deployment_id,
            Document.doc_type == "sow",
            Document.deleted_at.is_(None),
        )
        .order_by(Document.created_at.desc())
        .first()
    )


def _include_financial(db: Session, current: dict) -> bool:
    """Rates are BD-only (Satish, Q5/Q7): the API omits money fields unless
    the caller can EDIT vendors — viewers get the same shape, minus the money,
    and never know it's missing."""
    if current.get("is_admin"):
        return True
    from app.auth.permissions import has_permission
    return has_permission(db, current["id"], "vendors", "edit")


def _expired(d: Deployment) -> bool:
    """An active deployment whose billing end has passed reads as Ended even before the nightly sweep persists it."""
    return d.status == "active" and d.billing_end is not None and d.billing_end < date.today()


def _out(db: Session, d: Deployment, include_financial: bool = True) -> DeploymentOut:
    vendor = db.query(Company.name).filter(Company.id == d.vendor_company_id).scalar()
    cand = db.query(Candidate.full_name).filter(Candidate.id == d.candidate_id).scalar()
    jd_code = (
        db.query(JobDescription.code).filter(JobDescription.id == d.jd_id).scalar()
        if d.jd_id else None
    )
    sow = _sow_for(db, d.id)
    days = (d.billing_end - date.today()).days if d.billing_end else None
    rm_owner = (
        db.query(User.name).filter(User.id == d.rm_owner_id).scalar()
        if d.rm_owner_id else None
    )
    last_ci = (
        db.query(DeploymentCheckin)
        .filter(DeploymentCheckin.deployment_id == d.id)
        .order_by(DeploymentCheckin.created_at.desc())
        .first()
    )
    return DeploymentOut(
        id=d.id, vendor_company_id=d.vendor_company_id, vendor_name=vendor, payroll=d.payroll or "vendor",
        ended_reason=(f"SOW ended {d.billing_end:%d %b %Y}" if _expired(d) else None),
        candidate_id=d.candidate_id, contractor_name=cand,
        jd_id=d.jd_id, jd_code=jd_code,
        status=("ended" if _expired(d) else d.status), origin=d.origin,
        archived_at=d.deleted_at,
        previous_deployment_id=d.previous_deployment_id,
        monthly_rate=d.monthly_rate if include_financial else None,
        rate_currency=d.rate_currency if include_financial else None,
        role=d.role, work_location=d.work_location,
        onboarding_date=d.onboarding_date,
        billing_start=d.billing_start, billing_end=d.billing_end,
        notes=d.notes,
        sow_status=(
            "signed" if sow and sow.signed_at
            else "sent" if sow and sow.sent_at
            else "draft" if sow
            else "missing"
        ),
        sow_document_id=sow.id if sow else None,
        days_remaining=days,
        rm_owner_id=d.rm_owner_id,
        rm_owner_name=rm_owner,
        last_checkin_health=last_ci.health if last_ci else None,
        last_checkin_date=last_ci.checkin_date if last_ci else None,
        created_at=d.created_at,
    )


@router.get("", response_model=List[DeploymentOut])
def list_deployments(
    vendor_id: Optional[str] = None,
    status: Optional[str] = None,
    ending_within_days: Optional[int] = Query(None, ge=0, le=365),
    archived: bool = False,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """Who is deployed, filterable by vendor, status, or what ends soon.
    archived=true lists what was removed — the archive is a place, not a void."""
    q = db.query(Deployment).filter(Deployment.deleted_at.isnot(None) if archived else Deployment.deleted_at.is_(None))
    if vendor_id:
        q = q.filter(Deployment.vendor_company_id == vendor_id)
    if status == "ended":
        from sqlalchemy import and_, or_
        q = q.filter(or_(Deployment.status == "ended",
                         and_(Deployment.status == "active", Deployment.billing_end.isnot(None), Deployment.billing_end < date.today())))
    elif status == "active":
        from sqlalchemy import or_
        q = q.filter(Deployment.status == "active", or_(Deployment.billing_end.is_(None), Deployment.billing_end >= date.today()))
    elif status:
        q = q.filter(Deployment.status == status)
    if ending_within_days is not None:
        from datetime import timedelta

        cutoff = date.today() + timedelta(days=ending_within_days)
        q = q.filter(
            Deployment.billing_end.isnot(None),
            Deployment.billing_end <= cutoff,
            Deployment.status == "active",
        )
    rows = q.order_by(Deployment.created_at.desc()).limit(500).all()
    fin = _include_financial(db, current)
    return [_out(db, r, fin) for r in rows]


@router.get("/clients")
def client_options(
    db: Session = Depends(get_db),
    _: dict = Depends(require("vendors", "view")),
):
    """Client companies for the New-deployment picker — deliberately its own
    light endpoint: the people opening deployments hold vendors permissions,
    not necessarily companies ones."""
    rows = (
        db.query(Company.id, Company.name)
        .filter(Company.deleted_at.is_(None), Company.company_type == "client")
        .order_by(Company.name)
        .all()
    )
    return [{"id": i, "name": n} for i, n in rows]


# SOW access routes are static and must sit before /{deployment_id}
class SowCodeIn(BaseModel):
    deployment_id: Optional[str] = None


class SowUnlockIn(BaseModel):
    code: str
    deployment_id: Optional[str] = None


@router.get("/sow-access/me")
def sow_access_me(current: dict = Depends(require("vendors", "view")), db: Session = Depends(get_db)):
    """Whether the caller may see SOWs at all (allowlist) — the page hides the button for everyone else."""
    return {"allowed": sow_access.is_allowed(db, current["id"]), "unlock_minutes": get_settings().sow_unlock_minutes}


@router.post("/sow-access/send-code")
def sow_send_code(body: SowCodeIn, current: dict = Depends(require("vendors", "view")), db: Session = Depends(get_db)):
    u = sow_access.require_allowed(db, current["id"])
    out = sow_access.send_code(db, u, body.deployment_id)
    db.commit()
    return out


@router.post("/sow-access/unlock")
def sow_unlock(body: SowUnlockIn, current: dict = Depends(require("vendors", "view")), db: Session = Depends(get_db)):
    u = sow_access.require_allowed(db, current["id"])
    out = sow_access.unlock(db, u, body.code, body.deployment_id)
    db.commit()
    return out


@router.get("/{deployment_id}", response_model=List[DeploymentOut])
def deployment_chain(
    deployment_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """This deployment and everything it followed, oldest first.

    Returns the chain rather than one row because that IS the useful view: four
    extensions are four deployments, and total tenure only reads correctly with
    all of them.
    """
    d = (
        db.query(Deployment)
        .filter(Deployment.id == deployment_id, Deployment.deleted_at.is_(None))
        .first()
    )
    if not d:
        raise HTTPException(status_code=404, detail="Deployment not found")
    fin = _include_financial(db, current)
    return [_out(db, x, fin) for x in chain_of(db, d)]


@router.patch("/{deployment_id}", response_model=DeploymentOut)
def update_deployment(
    deployment_id: str,
    body: DeploymentUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Fill in the dates and location a SOW needs, or correct the rate."""
    d = (
        db.query(Deployment)
        .filter(Deployment.id == deployment_id, Deployment.deleted_at.is_(None))
        .first()
    )
    if not d:
        raise HTTPException(status_code=404, detail="Deployment not found")
    fields = body.model_dump(exclude_unset=True)
    if "status" in fields and fields["status"] not in DEPLOYMENT_STATUSES:
        raise HTTPException(status_code=400, detail=f"Unknown status: {fields['status']}")
    if "payroll" in fields and fields["payroll"] not in ("in_house", "vendor"):
        raise HTTPException(status_code=400, detail="payroll must be in_house or vendor")
    if fields.get("vendor_company_id"):
        c = db.get(Company, fields["vendor_company_id"])
        if not c or c.deleted_at:   # bench placements point this at the client company (services.deployments), so only existence is checked
            raise HTTPException(status_code=404, detail="Company not found")
    for k, v in fields.items():
        setattr(d, k, v)
    if fields.get("payroll") == "vendor" and not d.vendor_company_id:
        raise HTTPException(status_code=400, detail="Pick the vendor for a vendor-payroll resource")
    if d.billing_start and d.billing_end and d.billing_end < d.billing_start:
        raise HTTPException(status_code=400, detail="The end date is before the start date")
    db.commit()
    db.refresh(d)
    return _out(db, d, _include_financial(db, current))


class DeploymentCreate(BaseModel):
    """The manual door (2026-08-31). The automatic door — placement on a
    Requirement — stays primary; this covers the existing deployed book and
    deals closed outside the pipeline."""
    candidate_id: Optional[str] = None
    full_name: Optional[str] = None          # creates the person when no id
    client_company_id: Optional[str] = None
    client_name: Optional[str] = None        # creates the client when no id
    jd_id: Optional[str] = None
    origin: str = "new"                      # new | redeployment only —
                                             # extensions belong to the chain
    status: str = "pending"                  # pending | active
    onboarding_date: Optional[date] = None
    billing_start: Optional[date] = None
    billing_end: Optional[date] = None
    role: Optional[str] = None
    work_location: Optional[str] = None
    monthly_rate: Optional[float] = None     # ignored without the financial grant
    rm_owner_id: Optional[str] = None


@router.post("", response_model=DeploymentOut, status_code=201)
def create_deployment(
    data: DeploymentCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    if data.origin not in ("new", "redeployment"):
        raise HTTPException(400, "Manual deployments are 'new' or 'redeployment' — extensions come from the follow-on chain")
    if data.status not in ("pending", "active"):
        raise HTTPException(400, "Status is 'pending' or 'active'")
    if data.status == "active" and not data.billing_start:
        raise HTTPException(400, "'Already running' needs a billing start date")
    if data.billing_start and data.billing_end and data.billing_end < data.billing_start:
        raise HTTPException(400, "The end date is before the start date")

    # The person: an existing record, or a typed name that becomes one.
    cand = None
    if data.candidate_id:
        cand = db.query(Candidate).filter(
            Candidate.id == data.candidate_id, Candidate.deleted_at.is_(None)).first()
        if not cand:
            raise HTTPException(404, "Person not found")
    elif (data.full_name or "").strip():
        cand = Candidate(full_name=data.full_name.strip(), candidate_type="MR",
                         source="deployment", created_by=current["id"])
        db.add(cand)
        db.flush()
    else:
        raise HTTPException(400, "Pick a person or type a name")

    # The client: same rule.
    client = None
    if data.client_company_id:
        client = db.query(Company).filter(
            Company.id == data.client_company_id, Company.deleted_at.is_(None)).first()
        if not client:
            raise HTTPException(404, "Client not found")
    elif (data.client_name or "").strip():
        name = data.client_name.strip()
        client = db.query(Company).filter(
            Company.name.ilike(name), Company.deleted_at.is_(None)).first()
        if client is None:
            client = Company(name=name, company_type="client", status="active",
                             owner_id=current["id"])
            db.add(client)
            db.flush()
    else:
        raise HTTPException(400, "Pick a client or type its name")

    fin = _include_financial(db, current)
    d = Deployment(
        vendor_company_id=client.id,
        candidate_id=cand.id,
        jd_id=data.jd_id or None,
        status=data.status,
        origin=data.origin,
        monthly_rate=data.monthly_rate if fin else None,
        rate_currency="INR" if (fin and data.monthly_rate is not None) else None,
        role=(data.role or "").strip() or None,
        work_location=(data.work_location or "").strip() or None,
        onboarding_date=data.onboarding_date,
        billing_start=data.billing_start,
        billing_end=data.billing_end,
        rm_owner_id=data.rm_owner_id or current["id"],
        created_by_id=current["id"],
    )
    db.add(d)
    db.flush()

    log_activity(
        db, entity_type="company", entity_id=client.id,
        action="deployment_started", actor_id=current["id"],
        payload={"deployment_id": d.id, "candidate": cand.full_name, "origin": "manual"},
    )
    # Same kickoff as the automatic door — RM owner + admins, actor dropped.
    from app.models.permission import Profile
    from app.services.notifications import notify

    targets = [uid for uid in (d.rm_owner_id, d.created_by_id) if uid]
    admin_pid = db.query(Profile.id).filter(Profile.name == "Administrator").scalar()
    if admin_pid:
        targets += [u[0] for u in db.query(User.id).filter(
            User.profile_id == admin_pid, User.active.is_(True)).all()]
    targets = list(dict.fromkeys(targets))
    if targets:
        notify(
            db, user_ids=targets, actor_id=current["id"],
            kind="deployment_started",
            title=f"{cand.full_name} deployed to {client.name} — add SOW and billing dates",
            body="Opened manually. Nothing is billable until the SOW is signed and the billing dates are set.",
            entity_type="company", entity_id=client.id,
            also_email=True, email_link_path=f"/admin/deployments?open={d.id}",
            email_context={"contractor_name": cand.full_name, "vendor_name": client.name},
            bd_copy=False,
            email_dedupe_key=f"deployment-started:{d.id}",
        )
    db.commit()
    db.refresh(d)
    return _out(db, d, fin)


@router.delete("/{deployment_id}", response_model=DeploymentOut)
def archive_deployment(
    deployment_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Remove = archive. The row keeps its history and can be restored."""
    d = db.query(Deployment).filter(Deployment.id == deployment_id, Deployment.deleted_at.is_(None)).first()
    if not d:
        raise HTTPException(status_code=404, detail="Deployment not found")
    d.deleted_at = func.now()
    db.commit(); db.refresh(d)
    log_activity(db, entity_type="deployment", entity_id=d.id, action="archived", actor_id=current["id"], payload={})
    return _out(db, d, _include_financial(db, current))


@router.post("/{deployment_id}/restore", response_model=DeploymentOut)
def restore_deployment(
    deployment_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    d = db.query(Deployment).filter(Deployment.id == deployment_id, Deployment.deleted_at.isnot(None)).first()
    if not d:
        raise HTTPException(status_code=404, detail="Nothing to restore")
    d.deleted_at = None
    db.commit(); db.refresh(d)
    log_activity(db, entity_type="deployment", entity_id=d.id, action="restored", actor_id=current["id"], payload={})
    return _out(db, d, _include_financial(db, current))


@router.get("/{deployment_id}/checkins", response_model=list[CheckinOut])
def list_checkins(
    deployment_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("vendors", "view")),
):
    rows = (
        db.query(DeploymentCheckin, User.name)
        .outerjoin(User, User.id == DeploymentCheckin.created_by_id)
        .filter(DeploymentCheckin.deployment_id == deployment_id)
        .order_by(DeploymentCheckin.created_at.desc())
        .limit(200)
        .all()
    )
    return [
        CheckinOut(id=c.id, health=c.health, note=c.note, checkin_date=c.checkin_date,
                   author_name=name, created_at=c.created_at)
        for c, name in rows
    ]


@router.post("/{deployment_id}/checkins", response_model=CheckinOut)
def add_checkin(
    deployment_id: str,
    body: CheckinCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """The RM team's word on a running deployment. A 'problem' check-in
    escalates immediately; the others just become the record."""
    if body.health not in CHECKIN_HEALTH:
        raise HTTPException(status_code=400, detail=f"Unknown health: {body.health}")
    if not body.note.strip():
        raise HTTPException(status_code=400, detail="The note is the record — it is required")
    d = (
        db.query(Deployment)
        .filter(Deployment.id == deployment_id, Deployment.deleted_at.is_(None))
        .first()
    )
    if not d:
        raise HTTPException(status_code=404, detail="Deployment not found")
    ci = DeploymentCheckin(
        deployment_id=d.id, health=body.health, note=body.note.strip(),
        created_by_id=current["id"],
    )
    db.add(ci)
    db.flush()
    if body.health == "problem":
        _escalate_problem(db, d, ci, actor_id=current["id"])
    db.commit()
    db.refresh(ci)
    author = db.query(User.name).filter(User.id == current["id"]).scalar()
    return CheckinOut(id=ci.id, health=ci.health, note=ci.note,
                      checkin_date=ci.checkin_date, author_name=author,
                      created_at=ci.created_at)


def _escalate_problem(db: Session, d: Deployment, ci: DeploymentCheckin, actor_id: str) -> None:
    """A red check-in is the successor of resource_feedback_critical: the RM
    owner, whoever opened the deployment, and admins hear it now, not in a
    digest. notify() drops the actor, so the writer never emails themselves."""
    from app.models.permission import Profile
    from app.services.notifications import notify

    targets = [uid for uid in (d.rm_owner_id, d.created_by_id) if uid]
    admin_pid = db.query(Profile.id).filter(Profile.name == "Administrator").scalar()
    if admin_pid:
        targets += [u[0] for u in db.query(User.id).filter(
            User.profile_id == admin_pid, User.active.is_(True)).all()]
    targets = list(dict.fromkeys(targets))
    if not targets:
        return
    who = db.query(Candidate.full_name).filter(Candidate.id == d.candidate_id).scalar()
    client = db.query(Company.name).filter(Company.id == d.vendor_company_id).scalar()
    notify(
        db, user_ids=targets, actor_id=actor_id,
        kind="deployment_flagged",
        title=f"Problem flagged on {who or 'a deployment'} at {client or 'the client'}",
        body=ci.note[:500],
        entity_type="company", entity_id=d.vendor_company_id,
        also_email=True, email_link_path=f"/admin/deployments?open={d.id}",
        email_context={"contractor_name": who or "A contractor",
                       "vendor_name": client or "the client"},
        email_note=ci.note, email_note_label="The check-in",
        bd_copy=False,
        email_dedupe_key=f"deployment-flagged:{ci.id}",
    )


@router.post("/{deployment_id}/sow", response_model=DeploymentOut)
def upload_sow(
    deployment_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """File the SOW the CLIENT sent for this deployment.

    Deployments are client-side, and the paper flows the reverse of vendor
    engagements: the client issues the SOW, we take custody. So there is
    nothing to generate and no MSA to gate on — their legal owns the chain,
    ours is filing it. Re-uploading replaces the previous file (soft-deleted,
    so history keeps it): a bad scan should not be permanent.
    """
    d = (
        db.query(Deployment)
        .filter(Deployment.id == deployment_id, Deployment.deleted_at.is_(None))
        .first()
    )
    if not d:
        raise HTTPException(status_code=404, detail="Deployment not found")
    client = db.query(Company).filter(Company.id == d.vendor_company_id).first()
    cand = db.query(Candidate).filter(Candidate.id == d.candidate_id).first()

    blob = file.file.read()
    if not blob:
        raise HTTPException(status_code=400, detail="That file is empty")
    filename = file.filename or f"SOW - {cand.full_name if cand else deployment_id}.pdf"
    key = s3svc.make_key("deployment", d.id, filename)
    try:
        s3svc.put_object_bytes(key, blob)
    except Exception:
        log.exception("could not store SOW for deployment %s", d.id)
        raise HTTPException(status_code=500, detail="Could not store the file")

    prev = _sow_for(db, d.id)
    if prev:
        prev.deleted_at = func.now()

    db.add(Document(
        entity_type="deployment", entity_id=d.id,
        name=filename, s3_key=key,
        content_type=file.content_type or "application/octet-stream",
        size_bytes=len(blob),
        doc_type="sow", version=(prev.version + 1 if prev else 1),
        # "received" is not in documents_status_check — every SOW upload
        # 500'd on the insert. A countersigned SOW coming back to us IS
        # signed, and signed_at is stamped right here.
        status="signed", signed_at=func.now(),
        uploaded_by=current["id"],
    ))
    if client:
        log_activity(
            db, entity_type="company", entity_id=client.id,
            action="sow_uploaded", actor_id=current["id"],
            payload={"deployment_id": d.id,
                     "contractor": cand.full_name if cand else None,
                     "filename": filename,
                     "replaced": bool(prev)},
        )
    db.commit()
    db.refresh(d)
    return _out(db, d, _include_financial(db, current))


@router.get("/{deployment_id}/sow/download")
def download_sow(
    deployment_id: str,
    unlock: Optional[str] = Query(None, description="SOW unlock token from /deployments/sow-access/unlock"),
    inline: bool = False,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """Confidential: allowlist + a live unlock token, or nothing (2026-09-22)."""
    sow_access.require_allowed(db, current["id"])
    if not sow_access.verify_unlock(unlock, current["id"]):
        raise HTTPException(status_code=423, detail="Enter the SOW access code first")
    sow = _sow_for(db, deployment_id)
    if not sow:
        raise HTTPException(status_code=404, detail="No SOW on file yet — upload the client's copy")
    log_activity(db, entity_type="deployment", entity_id=deployment_id, action="sow_downloaded", actor_id=current["id"], payload={"document_id": sow.id, "name": sow.name})
    return {"url": s3svc.presign_get(sow.s3_key, sow.name, inline=inline), "filename": sow.name}


@router.post("/{deployment_id}/follow-on", response_model=DeploymentOut)
def follow_on(
    deployment_id: str,
    body: DeploymentFollowOn,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Extend, redeploy or replace — always creating a NEW deployment.

    Never an edit of the predecessor: its SOW is signed, and the whole point of
    the chain is that each period keeps the terms that actually applied to it.
    """
    if body.origin not in DEPLOYMENT_ORIGINS or body.origin == "new":
        raise HTTPException(status_code=400, detail=f"Unknown follow-on: {body.origin}")
    prev = (
        db.query(Deployment)
        .filter(Deployment.id == deployment_id, Deployment.deleted_at.is_(None))
        .first()
    )
    if not prev:
        raise HTTPException(status_code=404, detail="Deployment not found")
    if body.billing_end < body.billing_start:
        raise HTTPException(status_code=400, detail="The end date is before the start date")
    if body.origin == "replacement" and not body.contractor_id:
        raise HTTPException(status_code=400, detail="A replacement needs the new person")

    dep = create_followon(
        db, previous=prev, origin=body.origin, actor_id=current["id"],
        billing_start=body.billing_start, billing_end=body.billing_end,
        monthly_rate=body.monthly_rate, contractor_id=body.contractor_id,
        work_location=body.work_location,
    )
    db.commit()
    db.refresh(dep)
    return _out(db, dep, _include_financial(db, current))
