"""Monthly work reports — the team list, one report, and the approval workflow.

  GET  /work-reports                    month list for the caller's scope (+ missing people, totals)
  GET  /work-reports/mine               the caller's own reports, newest month first
  GET  /work-reports/export             team summary for a month (xlsx)
  POST /work-reports/generate           create missing / refresh untouched reports for a month
  GET  /work-reports/{id}               one report: snapshot, history, what the caller may do
  POST /work-reports/{id}/refresh       rebuild the snapshot (generated / rejected only)
  POST /work-reports/{id}/submit        employee → approver (generated → submitted, rejected → resubmitted)
  POST /work-reports/{id}/approve       approver
  POST /work-reports/{id}/reject        approver, feedback required
  POST /work-reports/{id}/reopen        admin only: approved → generated, reason required
  POST /work-reports/{id}/summarize-timesheet  AI-summarise the month's timesheets, then refresh
  GET  /work-reports/{id}/export        xlsx | pdf of the stored snapshot
  GET|POST /work-reports/activities     the caller's own added activities (PATCH / DELETE by id)
  GET  /work-reports/activities/{id}/attachment  presigned link, for whoever may see the report

Access is the `work_reports` permission module (see migration 0160). Reading
is scoped like timesheet reports — own / team (me + direct reports) /
department / all. Deciding needs edit at team scope or wider over the person,
and nobody decides their own report. A report outside the caller's scope is a
404, so its existence isn't confirmed.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth.jwt import get_current_user
from app.auth.permissions import get_scope, require
from app.auth.permissions_registry import scope_rank
from app.database import get_db
from app.models.permission import Profile
from app.models.user import User
from app.models.work_report import (
    ACTIVITY_CATEGORIES, AWAITING_STATUSES, REFRESHABLE_STATUSES, MonthlyWorkReport, MonthlyWorkReportEvent,
    WorkReportActivity,
)
from app.services import work_reports as svc
from app.services import work_report_export as export
from app.services.notifications import notify

log = logging.getLogger(__name__)
router = APIRouter(prefix="/work-reports", tags=["Monthly work reports"])
MODULE = "work_reports"
LINK = "/admin/work-reports"


# ── access ────────────────────────────────────────────────────────────────────
def _scope(db: Session, current: dict, action: str, module: str = MODULE) -> str:
    return "all" if current.get("is_admin") else get_scope(db, current["id"], module, action)


def _scoped_ids(db: Session, current: dict, action: str, module: str = MODULE) -> Optional[set[str]]:
    """User ids the caller reaches for (module, action); None = everyone."""
    scope, me = _scope(db, current, action, module), current["id"]
    if scope == "all":
        return None
    if scope == "department":
        u = db.get(User, me)
        if u and u.department_id:
            return {x.id for x in db.query(User.id).filter(User.department_id == u.department_id).all()} | {me}
        scope = "team"
    if scope == "team":
        return {me} | {x.id for x in db.query(User.id).filter(or_(User.manager_id == me, User.secondary_manager_id == me)).all()}
    if scope == "own":
        return {me}
    return set()


def _covers(db: Session, current: dict, action: str, user_id: str, module: str = MODULE) -> bool:
    ids = _scoped_ids(db, current, action, module)
    return ids is None or user_id in ids


def _can_decide(db: Session, current: dict, r: MonthlyWorkReport) -> bool:
    return (r.user_id != current["id"]
            and scope_rank(_scope(db, current, "edit")) >= scope_rank("team")
            and _covers(db, current, "edit", r.user_id))


def _can_refresh(db: Session, current: dict, r: MonthlyWorkReport) -> bool:
    return r.status in REFRESHABLE_STATUSES and _covers(db, current, "create", r.user_id)


def _get(db: Session, current: dict, report_id: str) -> MonthlyWorkReport:
    r = db.get(MonthlyWorkReport, report_id)
    if not r or not _covers(db, current, "view", r.user_id):
        raise HTTPException(404, "Report not found")
    return r


def _month(s: Optional[str]) -> date:
    if not s:
        return svc.previous_month()
    try:
        m = svc.parse_month(s)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if m > svc.ist_today():
        raise HTTPException(400, "That month hasn't started yet")
    return m


def _names(db: Session, ids) -> dict[str, str]:
    ids = [i for i in set(ids) if i]
    return {u.id: u.name for u in db.query(User.id, User.name).filter(User.id.in_(ids)).all()} if ids else {}


# ── shapes ────────────────────────────────────────────────────────────────────
def _row(r: MonthlyWorkReport, names: dict) -> dict:
    d = r.data or {}
    ts, rq, dp, sc = d.get("timesheet", {}), d.get("requirements", {}), d.get("deployments", {}), d.get("screenings", {})
    emp = d.get("employee", {})
    return {
        "report_id": r.id, "user_id": r.user_id, "month": r.month.strftime("%Y-%m"), "status": r.status,
        "name": emp.get("name"), "employee_code": emp.get("employee_code"), "email": emp.get("email"),
        "designation": emp.get("designation"), "department": emp.get("department"), "manager": emp.get("manager"),
        "partial": r.partial, "activity_count": r.activity_count, "issue_count": r.issue_count,
        "issues": [i["message"] for i in d.get("issues", []) if i.get("severity") == "warning"],
        "days_logged": ts.get("days_logged"), "hours": ts.get("hours"), "days_recorded": ts.get("days_recorded"),
        "working_days": ts.get("working_days"), "missing_days": len(ts.get("missing_dates") or []),
        "req_handled": rq.get("counts", {}).get("handled"), "req_completed": rq.get("counts", {}).get("completed"),
        "submitted": rq.get("counts", {}).get("submitted"), "placed": rq.get("counts", {}).get("placed"),
        "dep_handled": dp.get("counts", {}).get("handled"), "checkins": dp.get("counts", {}).get("checkins"),
        "screens_sent": sc.get("counts", {}).get("sent"), "screens_completed": sc.get("counts", {}).get("completed"),
        "completed": d.get("summary", {}).get("completed"), "pending": d.get("summary", {}).get("pending"),
        "manual_count": d.get("manual", {}).get("count", 0),
        "generated_at": r.generated_at, "submitted_at": r.submitted_at, "decided_at": r.decided_at,
        "decided_by": names.get(r.decided_by_id), "decision_note": r.decision_note,
    }


def _events(db: Session, r: MonthlyWorkReport) -> list[dict]:
    evs = db.query(MonthlyWorkReportEvent).filter(MonthlyWorkReportEvent.report_id == r.id).order_by(MonthlyWorkReportEvent.created_at).all()
    names = _names(db, [e.actor_id for e in evs])
    return [{"id": e.id, "event": e.event, "actor_id": e.actor_id, "actor": names.get(e.actor_id), "note": e.note,
             "from_status": e.from_status, "to_status": e.to_status, "created_at": e.created_at.isoformat()} for e in evs]


def _detail(db: Session, current: dict, r: MonthlyWorkReport) -> dict:
    names = _names(db, [r.decided_by_id, r.submitted_by_id, r.generated_by_id])
    month_over = svc.ist_today() > svc.month_end(r.month)
    is_owner = r.user_id == current["id"]
    return {
        **_row(r, names),
        "data": r.data,
        "employee_note": r.employee_note,
        "generated_by": names.get(r.generated_by_id) if r.generated_by_id else None,
        "generation_count": r.generation_count,
        "submitted_by": names.get(r.submitted_by_id),
        "events": _events(db, r),
        "month_over": month_over,
        "can": {
            "refresh": _can_refresh(db, current, r),
            "submit": is_owner and r.status in REFRESHABLE_STATUSES and month_over
                      and scope_rank(_scope(db, current, "edit")) >= scope_rank("own"),
            "decide": r.status in AWAITING_STATUSES and _can_decide(db, current, r),
            "reopen": bool(current.get("is_admin")) and r.status == "approved",
            "add_activity": is_owner and r.status in REFRESHABLE_STATUSES
                            and scope_rank(_scope(db, current, "edit")) >= scope_rank("own"),
            "summarize_month": r.status in REFRESHABLE_STATUSES and _covers(db, current, "edit", r.user_id, module="timesheets"),
            "export": _covers(db, current, "export", r.user_id),
        },
        "is_owner": is_owner,
    }


# ── list ──────────────────────────────────────────────────────────────────────
FILTERS = ("all", "awaiting", "generated", "submitted", "resubmitted", "approved", "rejected", "missing", "incomplete")


def _team_rows(db: Session, current: dict, month: date, q: Optional[str]) -> list[dict]:
    ids = _scoped_ids(db, current, "view")
    rq = db.query(MonthlyWorkReport).filter(MonthlyWorkReport.month == month)
    if ids is not None:
        rq = rq.filter(MonthlyWorkReport.user_id.in_(list(ids) or ["-"]))
    reports = rq.all()
    names = _names(db, [r.decided_by_id for r in reports])
    rows = [_row(r, names) for r in reports]

    have = {r.user_id for r in reports}
    expected = svc.expected_user_ids(db, month)
    if ids is not None:
        expected &= ids
    missing = expected - have
    if missing:
        for u in db.query(User).filter(User.id.in_(list(missing))).all():
            rows.append({"report_id": None, "user_id": u.id, "month": month.strftime("%Y-%m"), "status": "missing",
                         "name": u.name, "employee_code": u.employee_code, "email": u.email,
                         "designation": u.designation, "department": u.department, "issues": ["No report generated yet."],
                         "issue_count": 1, "activity_count": None})
    if q and q.strip():
        needle = q.strip().lower()
        rows = [r for r in rows if any(needle in (r.get(k) or "").lower() for k in ("name", "employee_code", "email"))]
    rows.sort(key=lambda r: (r["name"] or "").lower())
    return rows


def _match(r: dict, f: str) -> bool:
    if f == "all":
        return True
    if f == "awaiting":
        return r["status"] in AWAITING_STATUSES
    if f == "incomplete":
        return r["status"] != "missing" and (r.get("issue_count") or 0) > 0
    return r["status"] == f


@router.get("")
def list_reports(month: Optional[str] = None, q: Optional[str] = None, status: str = "all",
                 current: dict = Depends(require(MODULE, "view")), db: Session = Depends(get_db)):
    if status not in FILTERS:
        raise HTTPException(400, f"status must be one of {', '.join(FILTERS)}")
    m = _month(month)
    all_rows = _team_rows(db, current, m, q)
    count = lambda pred: sum(1 for r in all_rows if pred(r))  # noqa: E731
    have = [r for r in all_rows if r["status"] != "missing"]
    total = lambda k: round(sum((r.get(k) or 0) for r in have), 1)  # noqa: E731
    month_over = svc.ist_today() > svc.month_end(m)
    return {
        "month": m.strftime("%Y-%m"), "month_over": month_over,
        "scope": _scope(db, current, "view"),
        "can": {
            "generate": scope_rank(_scope(db, current, "create")) >= scope_rank("team"),
            "decide": scope_rank(_scope(db, current, "edit")) >= scope_rank("team"),
            "export": scope_rank(_scope(db, current, "export")) >= scope_rank("own"),
        },
        "counts": {
            "people": len(all_rows), "generated": count(lambda r: r["status"] == "generated"),
            "awaiting": count(lambda r: r["status"] in AWAITING_STATUSES),
            "submitted": count(lambda r: r["status"] == "submitted"), "resubmitted": count(lambda r: r["status"] == "resubmitted"),
            "approved": count(lambda r: r["status"] == "approved"), "rejected": count(lambda r: r["status"] == "rejected"),
            "missing": count(lambda r: r["status"] == "missing"), "incomplete": count(lambda r: _match(r, "incomplete")),
        },
        "totals": {k: total(k) for k in ("days_logged", "hours", "activity_count", "req_handled", "req_completed", "submitted",
                                         "placed", "dep_handled", "checkins", "screens_sent", "screens_completed", "completed", "pending")},
        "rows": [r for r in all_rows if _match(r, status)],
    }


@router.get("/mine")
def my_reports(current: dict = Depends(require(MODULE, "view")), db: Session = Depends(get_db)):
    reports = (db.query(MonthlyWorkReport).filter(MonthlyWorkReport.user_id == current["id"])
               .order_by(MonthlyWorkReport.month.desc()).all())
    names = _names(db, [r.decided_by_id for r in reports])
    last = svc.previous_month()
    return {
        "previous_month": last.strftime("%Y-%m"),
        "previous_month_missing": all(r.month != last for r in reports),
        "can_generate_own": scope_rank(_scope(db, current, "create")) >= scope_rank("own"),
        "rows": [_row(r, names) for r in reports],
    }


@router.get("/export")
def export_team(month: Optional[str] = None, q: Optional[str] = None, status: str = "all",
                current: dict = Depends(require(MODULE, "export")), db: Session = Depends(get_db)):
    m = _month(month)
    ids = _scoped_ids(db, current, "export")
    rows = [r for r in _team_rows(db, current, m, q) if _match(r, status) and (ids is None or r["user_id"] in ids)]
    body = export.team_xlsx(m, rows)
    return Response(content=body, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="work-reports-{m.strftime("%Y-%m")}.xlsx"'})


# ── generate ──────────────────────────────────────────────────────────────────
class GenerateIn(BaseModel):
    month: str
    user_ids: Optional[list[str]] = None


@router.post("/generate")
def generate(body: GenerateIn, current: dict = Depends(require(MODULE, "create")), db: Session = Depends(get_db)):
    m = _month(body.month)
    ids = _scoped_ids(db, current, "create")
    user_ids = body.user_ids
    if ids is not None:
        user_ids = [u for u in (user_ids or ids) if u in ids]
        if not user_ids:
            raise HTTPException(403, "None of those people are in your scope")
    try:
        out = svc.generate_month(db, m, actor_id=current["id"], user_ids=user_ids)
    except ValueError as e:
        raise HTTPException(400, str(e))
    out.pop("created_ids", None)
    return out


# ── activities the employee adds ──────────────────────────────────────────────
class ActivityIn(BaseModel):
    activity_date: date
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=1, max_length=4000)
    category: str
    project_name: Optional[str] = Field(None, max_length=200)
    link_url: Optional[str] = Field(None, max_length=1000)
    attachment_key: Optional[str] = Field(None, max_length=500)
    attachment_name: Optional[str] = Field(None, max_length=300)
    remove_attachment: bool = False   # edit only: without a new file the current one is kept unless this is set


def _report_for(db: Session, user_id: str, month: date) -> Optional[MonthlyWorkReport]:
    return db.query(MonthlyWorkReport).filter(MonthlyWorkReport.user_id == user_id, MonthlyWorkReport.month == month).first()


def _month_editable(db: Session, user_id: str, month: date) -> bool:
    """Added activities can change only while the month's report is with the employee."""
    r = _report_for(db, user_id, month)
    return r is None or r.status in REFRESHABLE_STATUSES


def _clean(body: ActivityIn) -> dict:
    if body.category not in ACTIVITY_CATEGORIES:
        raise HTTPException(400, f"category must be one of {', '.join(ACTIVITY_CATEGORIES)}")
    if body.activity_date > svc.ist_today():
        raise HTTPException(400, "An activity can't be dated in the future")
    link = (body.link_url or "").strip() or None
    if link and not re.match(r"^https?://", link, re.I):
        raise HTTPException(400, "Links must start with http:// or https://")
    key = (body.attachment_key or "").strip() or None
    if key and not key.startswith("attachments/"):
        raise HTTPException(400, "Invalid attachment")
    return {"activity_date": body.activity_date, "month": body.activity_date.replace(day=1),
            "title": body.title.strip(), "description": body.description.strip(), "category": body.category,
            "project_name": (body.project_name or "").strip() or None, "link_url": link,
            "attachment_key": key, "attachment_name": ((body.attachment_name or "").strip() or None) if key else None}


def _sync_report(db: Session, user_id: str, month: date, actor_id: str, event: str, title: str) -> None:
    """Keep an existing (still editable) report's snapshot in step with the change."""
    r = _report_for(db, user_id, month)
    if r is not None and r.status in REFRESHABLE_STATUSES:
        svc.log_event(db, r, event, actor_id, note=title, from_status=r.status)
        svc.refresh_report(db, r, actor_id, record=False)


def _own_activity(db: Session, current: dict, activity_id: str) -> WorkReportActivity:
    a = db.get(WorkReportActivity, activity_id)
    if not a or a.deleted_at is not None or a.user_id != current["id"]:
        raise HTTPException(404, "Activity not found")
    if not _month_editable(db, a.user_id, a.month):
        raise HTTPException(409, "This month's report has been submitted — its activities are read-only until it's sent back")
    return a


@router.get("/activities")
def list_activities(month: Optional[str] = None, current: dict = Depends(require(MODULE, "view")), db: Session = Depends(get_db)):
    """The caller's own added activities for a month (default: this month)."""
    m = _month(month) if month else svc.ist_today().replace(day=1)
    rows = (db.query(WorkReportActivity).filter(WorkReportActivity.user_id == current["id"], WorkReportActivity.month == m,
                                                WorkReportActivity.deleted_at.is_(None))
            .order_by(WorkReportActivity.activity_date, WorkReportActivity.created_at).all())
    r = _report_for(db, current["id"], m)
    return {"month": m.strftime("%Y-%m"), "categories": list(ACTIVITY_CATEGORIES),
            "editable": _month_editable(db, current["id"], m)
                        and scope_rank(_scope(db, current, "edit")) >= scope_rank("own"),
            "report_id": r.id if r else None, "report_status": r.status if r else None,
            "items": [svc.manual_row(a) for a in rows]}


@router.post("/activities")
def add_activity(body: ActivityIn, current: dict = Depends(require(MODULE, "edit")), db: Session = Depends(get_db)):
    f = _clean(body)
    if not _month_editable(db, current["id"], f["month"]):
        raise HTTPException(409, "That month's report has been submitted — activities can't be added until it's sent back")
    # Always the caller's own month: there is no user_id to send.
    a = WorkReportActivity(user_id=current["id"], created_by_id=current["id"], updated_by_id=current["id"], **f)
    db.add(a)
    db.flush()
    _sync_report(db, current["id"], f["month"], current["id"], "activity_added", a.title)
    db.commit()
    return svc.manual_row(a)


@router.patch("/activities/{activity_id}")
def edit_activity(activity_id: str, body: ActivityIn, current: dict = Depends(require(MODULE, "edit")), db: Session = Depends(get_db)):
    a = _own_activity(db, current, activity_id)
    f = _clean(body)
    if f["month"] != a.month:
        raise HTTPException(400, "Keep the date within the same month — add a new activity for another month")
    if not f["attachment_key"] and not body.remove_attachment:
        f.pop("attachment_key"); f.pop("attachment_name")
    for k, v in f.items():
        setattr(a, k, v)
    a.updated_by_id = current["id"]
    db.flush()
    _sync_report(db, a.user_id, a.month, current["id"], "activity_edited", a.title)
    db.commit()
    db.refresh(a)
    return svc.manual_row(a)


@router.delete("/activities/{activity_id}")
def delete_activity(activity_id: str, current: dict = Depends(require(MODULE, "edit")), db: Session = Depends(get_db)):
    a = _own_activity(db, current, activity_id)
    a.deleted_at = datetime.now(timezone.utc)
    a.updated_by_id = current["id"]
    db.flush()
    _sync_report(db, a.user_id, a.month, current["id"], "activity_deleted", a.title)
    db.commit()
    return {"ok": True}


@router.get("/activities/{activity_id}/attachment")
def activity_attachment(activity_id: str, current: dict = Depends(require(MODULE, "view")), db: Session = Depends(get_db)):
    """Short-lived link to an activity's file, for whoever may see that person's report."""
    a = db.get(WorkReportActivity, activity_id)
    if not a or not a.attachment_key or not _covers(db, current, "view", a.user_id):
        raise HTTPException(404, "Attachment not found")
    from app.services import s3 as s3svc
    try:
        return {"url": s3svc.presign_get_asset(a.attachment_key), "name": a.attachment_name}
    except Exception:
        log.exception("activity attachment presign failed id=%s", a.id)
        raise HTTPException(503, "File storage isn't reachable right now")


# ── one report ────────────────────────────────────────────────────────────────
@router.get("/{report_id}")
def get_report(report_id: str, current: dict = Depends(require(MODULE, "view")), db: Session = Depends(get_db)):
    return _detail(db, current, _get(db, current, report_id))


@router.post("/{report_id}/refresh")
def refresh(report_id: str, current: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    r = _get(db, current, report_id)
    if r.status not in REFRESHABLE_STATUSES:
        raise HTTPException(409, "A submitted or approved report is frozen — it can't be rebuilt")
    if not _can_refresh(db, current, r):
        raise HTTPException(403, "Missing permission: create on work_reports")
    try:
        svc.refresh_report(db, r, current["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return _detail(db, current, r)


class NoteIn(BaseModel):
    note: Optional[str] = Field(None, max_length=4000)


def _approvers(db: Session, r: MonthlyWorkReport) -> list[str]:
    """The person's managers who can decide it; otherwise the Administrators."""
    u = db.get(User, r.user_id)
    ids = []
    for mid in (u.manager_id, u.secondary_manager_id) if u else ():
        if mid and mid != r.user_id and scope_rank(get_scope(db, mid, MODULE, "edit")) >= scope_rank("team"):
            ids.append(mid)
    if ids:
        return ids
    admin = db.query(Profile.id).filter(Profile.name == "Administrator").scalar()
    return [x.id for x in db.query(User.id).filter(User.profile_id == admin, User.active.is_(True), User.id != r.user_id).all()] if admin else []


def _month_label(r: MonthlyWorkReport) -> str:
    return r.month.strftime("%B %Y")


@router.post("/{report_id}/submit")
def submit(report_id: str, body: NoteIn, current: dict = Depends(require(MODULE, "edit")), db: Session = Depends(get_db)):
    r = _get(db, current, report_id)
    if r.user_id != current["id"]:
        raise HTTPException(403, "Only the employee can submit their own report")
    if r.status not in REFRESHABLE_STATUSES:
        raise HTTPException(409, f"This report is already {export.STATUS_LABEL.get(r.status, r.status).lower()}")
    if svc.ist_today() <= svc.month_end(r.month):
        raise HTTPException(400, f"{_month_label(r)} isn't over yet — submit once the month has ended")
    if r.partial:
        # Built while the month was running: bring it up to the full month first.
        svc.refresh_report(db, r, current["id"])
    before = r.status
    r.status = "resubmitted" if before == "rejected" else "submitted"
    r.employee_note = (body.note or "").strip() or None
    r.submitted_at = datetime.now(timezone.utc)
    r.submitted_by_id = current["id"]
    svc.log_event(db, r, r.status, current["id"], note=r.employee_note, from_status=before)
    db.flush()
    try:
        notify(db, user_ids=_approvers(db, r), actor_id=current["id"], kind="work_report_submitted",
               title=f"{'Resubmitted' if r.status == 'resubmitted' else 'Submitted'}: {current['name']}'s {_month_label(r)} work report",
               body=r.employee_note or "Waiting for your approval.", entity_type="work_report", entity_id=r.id)
    except Exception:
        log.exception("work_report_submitted notify failed report=%s", r.id)
    db.commit()
    return _detail(db, current, r)


def _decide(db: Session, current: dict, report_id: str, approve: bool, note: Optional[str]) -> dict:
    r = _get(db, current, report_id)
    if r.user_id == current["id"]:
        raise HTTPException(403, "You can't approve or reject your own report")
    if not _can_decide(db, current, r):
        raise HTTPException(403, "Missing permission: edit on work_reports for this person")
    if r.status not in AWAITING_STATUSES:
        raise HTTPException(409, "Only a submitted or resubmitted report can be decided")
    note = (note or "").strip() or None
    if not approve and not note:
        raise HTTPException(400, "Add feedback so the employee knows what to fix")
    before = r.status
    r.status = "approved" if approve else "rejected"
    r.decided_at = datetime.now(timezone.utc)
    r.decided_by_id = current["id"]
    r.decision_note = note
    svc.log_event(db, r, r.status, current["id"], note=note, from_status=before)
    db.flush()
    try:
        notify(db, user_ids=[r.user_id], actor_id=current["id"], kind=f"work_report_{r.status}",
               title=f"Your {_month_label(r)} work report was {r.status}",
               body=note or f"{'Approved' if approve else 'Rejected'} by {current['name']}.",
               entity_type="work_report", entity_id=r.id)
    except Exception:
        log.exception("work_report decision notify failed report=%s", r.id)
    db.commit()
    return _detail(db, current, r)


@router.post("/{report_id}/approve")
def approve(report_id: str, body: NoteIn, current: dict = Depends(require(MODULE, "edit", "team")), db: Session = Depends(get_db)):
    return _decide(db, current, report_id, True, body.note)


@router.post("/{report_id}/reject")
def reject(report_id: str, body: NoteIn, current: dict = Depends(require(MODULE, "edit", "team")), db: Session = Depends(get_db)):
    return _decide(db, current, report_id, False, body.note)


@router.post("/{report_id}/reopen")
def reopen(report_id: str, body: NoteIn, current: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    if not current.get("is_admin"):
        raise HTTPException(403, "Only an administrator can reopen an approved report")
    r = _get(db, current, report_id)
    if r.status != "approved":
        raise HTTPException(409, "Only an approved report can be reopened")
    note = (body.note or "").strip()
    if not note:
        raise HTTPException(400, "Say why the approved report is being reopened")
    r.status = "generated"
    svc.log_event(db, r, "reopened", current["id"], note=note, from_status="approved")
    db.commit()
    return _detail(db, current, r)


@router.post("/{report_id}/summarize-timesheet")
def summarize_timesheet(report_id: str, current: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """AI-summarise the month's timesheets (if there's no current summary), then
    rebuild the snapshot. Only while the report is with the employee."""
    from app.services import timesheet_summaries as ts_svc
    r = _get(db, current, report_id)
    if r.status not in REFRESHABLE_STATUSES:
        raise HTTPException(409, "A submitted or approved report is frozen")
    if not _covers(db, current, "edit", r.user_id, module="timesheets"):
        raise HTTPException(403, "Only the employee or an authorised reviewer can summarise this month")
    try:
        out = ts_svc.generate(db, r.user_id, r.month, current["id"])
    except ts_svc.SummaryError as e:
        raise HTTPException(e.status, str(e))
    svc.refresh_report(db, r, current["id"], record=False)
    svc.log_event(db, r, "summarized", current["id"], note=f"AI summary of the month's timesheets ({out['status']})", from_status=r.status)
    db.commit()
    return {**_detail(db, current, r), "summarize_status": out["status"]}


@router.get("/{report_id}/export")
def export_one(report_id: str, format: str = Query("xlsx", pattern="^(xlsx|pdf)$"),
               current: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    r = _get(db, current, report_id)
    if not _covers(db, current, "export", r.user_id):
        raise HTTPException(403, "Missing permission: export on work_reports")
    d = _detail(db, current, r)
    meta = {k: d.get(k) for k in ("status", "decided_by", "decision_note", "employee_note", "events")}
    meta["submitted_at"] = r.submitted_at.isoformat() if r.submitted_at else None
    meta["decided_at"] = r.decided_at.isoformat() if r.decided_at else None
    slug = re.sub(r"[^A-Za-z0-9]+", "-", (r.data or {}).get("employee", {}).get("name") or "employee").strip("-").lower()
    fname = f"work-report-{slug}-{r.month.strftime('%Y-%m')}.{format}"
    if format == "pdf":
        return Response(content=export.report_pdf(r.data, meta), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"'})
    return Response(content=export.report_xlsx(r.data, meta),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})
