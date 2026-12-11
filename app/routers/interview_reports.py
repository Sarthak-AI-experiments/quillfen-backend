"""Interview reports — recruiter/BD authored, admin approved with feedback.

Flow:
    recruiter/BD submits a report on an interview  (status=pending)
        → admin reviews: approve | reject | request_revision  (+ feedback)
        → on request_revision the author can edit and it returns to pending.

Lives in Report Management. List is role-aware: admins see everything;
non-admins see the reports they submitted.
"""
from typing import List
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.permissions import require
from app.models.interview import Interview, InterviewReport, InterviewReportStep
from app.schemas.interview_report import (
    InterviewReportCreate, InterviewReportUpdate, InterviewReportDecision,
    InterviewReportListRequest, InterviewReportOut, InterviewReportStepOut,
)

router = APIRouter(prefix="/interview-reports", tags=["Interview Reports"])

# Terminal-ish statuses the author may not edit (only admin re-opens via revision).
_AUTHOR_EDITABLE = ("pending", "needs_revision")


def _to_out(r: InterviewReport) -> InterviewReportOut:
    return InterviewReportOut(
        id=r.id,
        interview_id=r.interview_id,
        candidate_id=r.candidate_id,
        jd_id=r.jd_id,
        company_id=r.company_id,
        summary=r.summary,
        recommendation=r.recommendation,
        rating=r.rating,
        status=r.status,
        submitted_by_id=r.submitted_by_id,
        submitted_at=r.submitted_at,
        approver_id=r.approver_id,
        approver_feedback=r.approver_feedback,
        reviewed_at=r.reviewed_at,
        custom_fields=r.custom_fields or {},
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


def _log(db: Session, report_id: str, step: str, actor_id: str, note: str | None = None) -> None:
    db.add(InterviewReportStep(report_id=report_id, step=step, actor_id=actor_id, note=note))


@router.post("", response_model=InterviewReportOut)
def submit(
    data: InterviewReportCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "create")),
):
    """Recruiter/BD submits a report for an interview. Denormalises the
    candidate/jd/company off the interview so the report carries the pipeline."""
    iv = db.query(Interview).filter(Interview.id == data.interview_id).first()
    if not iv:
        raise HTTPException(status_code=404, detail="Interview not found")

    r = InterviewReport(
        interview_id=iv.id,
        candidate_id=iv.candidate_id,
        jd_id=iv.jd_id,
        company_id=iv.company_id,
        summary=data.summary,
        recommendation=data.recommendation,
        rating=data.rating,
        status="pending",
        submitted_by_id=current["id"],
        submitted_at=datetime.now(timezone.utc),
        custom_fields=data.custom_fields or {},
    )
    db.add(r)
    db.flush()
    _log(db, r.id, "submitted", current["id"], note="Report submitted for approval")
    db.commit()
    db.refresh(r)
    return _to_out(r)


@router.post("/list", response_model=List[InterviewReportOut])
def list_reports(
    body: InterviewReportListRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "view")),
):
    q = db.query(InterviewReport).filter(InterviewReport.deleted_at.is_(None))
    # Role scope: admins see all; everyone else only their own submissions.
    if body.mine or not current["is_admin"]:
        q = q.filter(InterviewReport.submitted_by_id == current["id"])
    if body.status:
        q = q.filter(InterviewReport.status.in_(body.status))
    if body.candidate_id:
        q = q.filter(InterviewReport.candidate_id == body.candidate_id)
    if body.jd_id:
        q = q.filter(InterviewReport.jd_id == body.jd_id)
    if body.company_id:
        q = q.filter(InterviewReport.company_id == body.company_id)
    rows = (
        q.order_by(InterviewReport.submitted_at.desc())
        .offset(body.offset).limit(body.limit).all()
    )
    return [_to_out(r) for r in rows]


@router.get("/{report_id}", response_model=InterviewReportOut)
def get_report(
    report_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "view")),
):
    r = db.query(InterviewReport).filter(
        InterviewReport.id == report_id, InterviewReport.deleted_at.is_(None),
    ).first()
    if not r:
        raise HTTPException(status_code=404, detail="Report not found")
    if not current["is_admin"] and r.submitted_by_id != current["id"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    return _to_out(r)


@router.get("/{report_id}/steps", response_model=List[InterviewReportStepOut])
def list_steps(
    report_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "view")),
):
    rows = (
        db.query(InterviewReportStep)
        .filter(InterviewReportStep.report_id == report_id)
        .order_by(InterviewReportStep.created_at)
        .all()
    )
    return [
        InterviewReportStepOut(
            id=s.id, report_id=s.report_id, step=s.step,
            actor_id=s.actor_id, note=s.note, created_at=s.created_at,
        )
        for s in rows
    ]


@router.patch("/{report_id}", response_model=InterviewReportOut)
def edit_report(
    report_id: str,
    data: InterviewReportUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "edit")),
):
    """Author edits their report while it's pending or needs_revision.
    A needs_revision edit moves it back to pending for re-review."""
    r = db.query(InterviewReport).filter(
        InterviewReport.id == report_id, InterviewReport.deleted_at.is_(None),
    ).first()
    if not r:
        raise HTTPException(status_code=404, detail="Report not found")
    if not current["is_admin"] and r.submitted_by_id != current["id"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    if r.status not in _AUTHOR_EDITABLE:
        raise HTTPException(status_code=400, detail=f"Cannot edit a {r.status} report")

    fields = data.model_dump(exclude_unset=True)
    for k, v in fields.items():
        setattr(r, k, v)
    resubmitted = r.status == "needs_revision"
    if resubmitted:
        r.status = "pending"
    _log(db, r.id, "edited", current["id"],
         note="Revised and resubmitted" if resubmitted else "Report edited")
    db.commit()
    db.refresh(r)
    return _to_out(r)


@router.post("/{report_id}/decide", response_model=InterviewReportOut)
def decide(
    report_id: str,
    data: InterviewReportDecision,
    db: Session = Depends(get_db),
    current: dict = Depends(require("interviews", "edit", min_scope="all")),
):
    """Admin (scope 'all') approves / rejects / requests revision, with feedback."""
    r = db.query(InterviewReport).filter(
        InterviewReport.id == report_id, InterviewReport.deleted_at.is_(None),
    ).first()
    if not r:
        raise HTTPException(status_code=404, detail="Report not found")
    if r.status not in ("pending", "needs_revision"):
        raise HTTPException(status_code=400, detail=f"Report is already {r.status}")

    status_map = {
        "approve": "approved",
        "reject": "rejected",
        "request_revision": "needs_revision",
    }
    step_map = {
        "approve": "approved",
        "reject": "rejected",
        "request_revision": "revision_requested",
    }
    r.status = status_map[data.action]
    r.approver_id = current["id"]
    r.approver_feedback = data.feedback
    r.reviewed_at = datetime.now(timezone.utc)
    _log(db, r.id, step_map[data.action], current["id"], note=data.feedback)
    db.commit()
    db.refresh(r)
    return _to_out(r)
