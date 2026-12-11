"""Leave → Reports (2026-09-19): payroll sheet, attendance by month, approvals by approver.

Payroll reads only what already exists — the nightly attendance record, approved leave, the month close row —
so there is one definition of "present". Numbers per person end in payable days and loss-of-pay (LOP) days:

  working    weekdays in the month minus non-optional holidays (same for everyone)
  present    attendance status present (WFH counts as present); half = 0.5
  paid/unpaid leave   leave_paid / leave_unpaid statuses (approved requests only; pending are listed, not counted)
  absent     working day with no note and no approved leave; provisional (fixable) until close
  payable    present + 0.5·half + paid leave + holidays
  LOP        absent + unpaid leave
  not tracked   people with attendance switched off: payable = working − unpaid leave, LOP = unpaid leave

Scope follows the leaves permission ladder (all / department / team). CSV via format=csv.
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth.permissions import get_scope, require
from app.database import get_db
from app.models.attendance import AttendanceDay, AttendanceMonth
from app.models.leave import Holiday, LeaveRequest, LeaveType
from app.models.org import Department
from app.models.user import User
from app.services import leave_reports as leave_reports_svc

router = APIRouter(prefix="/leave-reports", tags=["Leave reports"])
IST = ZoneInfo("Asia/Kolkata")


# ── scope + filters ───────────────────────────────────────────────────────────
def _scope_ids(db: Session, current: dict) -> tuple[str, Optional[list[str]]]:
    if current.get("is_admin"):
        return "all", None
    scope = get_scope(db, current["id"], "leaves", "view")
    me = current["id"]
    if scope == "all":
        return "all", None
    if scope == "department":
        u = db.get(User, me)
        if u and u.department_id:
            return "department", [x.id for x in db.query(User.id).filter(User.department_id == u.department_id).all()] or [me]
        scope = "team"
    reports = [x.id for x in db.query(User.id).filter(or_(User.manager_id == me, User.secondary_manager_id == me)).all()]
    return "team", [me, *reports]


def _people(db: Session, current: dict, department_id: Optional[str], manager_id: Optional[str]) -> tuple[str, dict]:
    scope, ids = _scope_ids(db, current)
    q = db.query(User).filter(User.active.is_(True), User.lifecycle_stage == "active")
    if ids is not None:
        q = q.filter(User.id.in_(ids or ["-"]))
    if department_id:
        q = q.filter(User.department_id == department_id)
    if manager_id:
        q = q.filter(or_(User.manager_id == manager_id, User.secondary_manager_id == manager_id))
    return scope, {u.id: u for u in q.order_by(User.name).all()}


def _month_range(month: str) -> tuple[date, date]:
    try:
        y, m = int(month[:4]), int(month[5:7])
        start = date(y, m, 1)
    except Exception:
        raise HTTPException(400, "month must be YYYY-MM")
    end = (date(y + (m // 12), (m % 12) + 1, 1) - timedelta(days=1))
    return start, end


def _options(db: Session, users: dict) -> dict:
    mgr_ids = {u.manager_id for u in users.values() if u.manager_id}
    return {
        "departments": [{"id": d.id, "name": d.name} for d in db.query(Department).order_by(Department.name).all()],
        "managers": [{"id": u.id, "name": u.name} for u in db.query(User).filter(User.id.in_(list(mgr_ids) or ["-"])).order_by(User.name).all()],
    }


def _csv(rows: list[list], headers: list[str], name: str) -> PlainTextResponse:
    buf = io.StringIO(); w = csv.writer(buf); w.writerow(headers)
    for r in rows:
        w.writerow(r)
    return PlainTextResponse(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ── payroll ───────────────────────────────────────────────────────────────────
@router.get("/payroll")
def payroll(month: str, department_id: Optional[str] = None, manager_id: Optional[str] = None, format: Optional[str] = None,
            current: dict = Depends(require("leaves", "view", min_scope="team")), db: Session = Depends(get_db)):
    start, end = _month_range(month)
    today = datetime.now(IST).date()
    until = min(end, today - timedelta(days=1))          # the nightly record runs through yesterday
    scope, users = _people(db, current, department_id, manager_id)
    uids = list(users) or ["-"]
    holidays = {h.date: h.name for h in db.query(Holiday).filter(Holiday.optional.is_(False), Holiday.date >= start, Holiday.date <= end).all()}
    working = [d for d in (start + timedelta(days=i) for i in range((end - start).days + 1)) if d.weekday() < 5 and d not in holidays]
    working_n = len(working)
    counted_working = [d for d in working if d <= until]

    rows = db.query(AttendanceDay).filter(AttendanceDay.user_id.in_(uids), AttendanceDay.day >= start, AttendanceDay.day <= end).all()
    per: dict[str, dict] = {uid: defaultdict(float) for uid in users}
    for r in rows:
        c = per[r.user_id]
        if r.status == "present": c["present"] += 1
        elif r.status == "half_day": c["half"] += 1
        elif r.status == "leave_paid": c["paid"] += 1
        elif r.status == "leave_unpaid": c["unpaid"] += 1
        elif r.status == "absent":
            c["absent"] += 1
            if r.provisional: c["fixable"] += 1
        elif r.status == "holiday": c["holiday"] += 1
        elif r.status == "not_tracked": c["not_tracked"] += 1
        if r.decided_by == "override": c["overrides"] += 1

    # leave requests touching the month: approved (already in the record) and pending (listed, not counted)
    types = {t.id: t for t in db.query(LeaveType).all()}
    reqs = (db.query(LeaveRequest).filter(LeaveRequest.deleted_at.is_(None), LeaveRequest.user_id.in_(uids),
                                          LeaveRequest.status.in_(["approved", "pending"]), LeaveRequest.start_date <= end, LeaveRequest.end_date >= start)
            .order_by(LeaveRequest.start_date).all())
    leave_rows, pending_days = [], defaultdict(float)
    for r in reqs:
        lt = types.get(r.leave_type_id)
        a, b = max(r.start_date, start), min(r.end_date, end)
        in_month = sum(1 for i in range((b - a).days + 1) if (a + timedelta(days=i)).weekday() < 5 and (a + timedelta(days=i)) not in holidays)
        days = 0.5 if r.half_day else float(in_month)
        if r.status == "pending":
            pending_days[r.user_id] += days
        leave_rows.append({"id": r.id, "user_id": r.user_id, "name": users[r.user_id].name, "type": lt.name if lt else "Leave", "kind": lt.kind if lt else "leave",
                           "paid": bool(lt.paid) if lt else True, "start_date": r.start_date.isoformat(), "end_date": r.end_date.isoformat(),
                           "days": days, "sandwich_days": float(r.sandwich_days or 0), "lop_days": float(r.lop_days or 0), "status": r.status, "half_day": bool(r.half_day)})

    people = []
    for uid, u in users.items():
        c = per[uid]
        tracked = u.attendance_tracked is not False
        if tracked:
            payable = c["present"] + 0.5 * c["half"] + c["paid"] + c["holiday"]
            lop = c["absent"] + c["unpaid"]
        else:
            payable = float(working_n) - c["unpaid"]
            lop = c["unpaid"]
        people.append({"user_id": uid, "name": u.name, "department": u.department, "tracked": tracked,
                       "working": working_n, "present": c["present"], "half": c["half"], "paid": c["paid"], "unpaid": c["unpaid"],
                       "absent": c["absent"], "fixable": c["fixable"], "holiday": c["holiday"], "overrides": c["overrides"],
                       "payable": round(payable, 1), "lop": round(lop, 1), "pending_days": pending_days.get(uid, 0.0)})
    people.sort(key=lambda p: (-p["lop"], p["name"]))

    if format == "csv":
        hdr = ["Person", "Department", "Tracked", "Working days", "Present", "Half days", "Paid leave", "Unpaid leave", "Absent", "Holidays", "Payable days", "LOP days", "Still fixable", "Pending leave days"]
        return _csv([[p["name"], p["department"] or "", "yes" if p["tracked"] else "no", p["working"], p["present"], p["half"], p["paid"], p["unpaid"], p["absent"], p["holiday"], p["payable"], p["lop"], p["fixable"], p["pending_days"]] for p in people],
                    hdr, f"payroll-{month}.csv")

    am = db.query(AttendanceMonth).filter(AttendanceMonth.month == month).first()
    closed_by = db.query(User.name).filter(User.id == am.closed_by).scalar() if am and getattr(am, "closed_by", None) else None
    prev_month = (start - timedelta(days=1)).strftime("%Y-%m")
    prev = db.query(AttendanceMonth).filter(AttendanceMonth.month == prev_month).first()
    carried = []
    for k, v in ((prev.carried or {}).items() if prev and isinstance(prev.carried, dict) else []):
        entries = v if isinstance(v, list) else [v]
        for e in entries:
            if isinstance(e, dict):
                carried.append({"user_id": k, "name": users[k].name if k in users else (db.query(User.name).filter(User.id == k).scalar() or k), **{kk: e.get(kk) for kk in ("day", "from", "to", "days", "note")}})
    tracked = [p for p in people if p["tracked"]]
    by_dept: dict[str, dict] = defaultdict(lambda: {"people": 0, "payable": 0.0, "lop": 0.0, "fixable": 0.0})
    for p in people:
        d = by_dept[p["department"] or "—"]; d["people"] += 1; d["payable"] += p["payable"]; d["lop"] += p["lop"]; d["fixable"] += p["fixable"]
    return {
        "month": month, "from": start, "to": end, "counted_until": until, "generated_at": datetime.now(timezone.utc), "scope": scope,
        "state": {"status": am.status if am else "open", "closed_at": getattr(am, "closed_at", None) if am else None, "closed_by": closed_by,
                  "export_version": am.export_version if am else 0, "reopened_at": getattr(am, "reopened_at", None) if am else None},
        "working_days": working_n, "counted_working_days": len(counted_working), "holidays": [{"date": d.isoformat(), "name": n} for d, n in sorted(holidays.items())],
        "total": {"people": len(people), "tracked": len(tracked), "not_tracked": len(people) - len(tracked),
                  "payable": round(sum(p["payable"] for p in people), 1), "lop": round(sum(p["lop"] for p in people), 1),
                  "present": sum(p["present"] for p in tracked), "half": sum(p["half"] for p in tracked), "paid": sum(p["paid"] for p in people),
                  "unpaid": sum(p["unpaid"] for p in people), "absent": sum(p["absent"] for p in tracked), "fixable": sum(p["fixable"] for p in tracked),
                  "pending_requests": sum(1 for r in leave_rows if r["status"] == "pending"), "pending_days": round(sum(pending_days.values()), 1),
                  "overrides": sum(p["overrides"] for p in people)},
        "people": people, "leave": leave_rows, "carried": carried,
        "by_department": sorted([{"department": k, **{kk: round(vv, 1) if isinstance(vv, float) else vv for kk, vv in v.items()}} for k, v in by_dept.items()], key=lambda r: -r["lop"]),
        "options": _options(db, users),
    }


# ── leave summary (the old Leave Summary page, unchanged maths) ──────────────
@router.get("/leave-summary")
def leave_summary(month: str, department_id: Optional[str] = None, manager_id: Optional[str] = None, format: Optional[str] = None,
                  current: dict = Depends(require("leaves", "view", min_scope="team")), db: Session = Depends(get_db)):
    try:
        rng = leave_reports_svc.MonthRange.from_string(month)
    except ValueError as e:
        raise HTTPException(400, str(e))
    scope, users = _people(db, current, department_id, manager_id)
    summary = leave_reports_svc.leave_summary(db, month=rng, user_ids=list(users) or ["-"])
    if format == "csv":
        return _csv([list(r) for r in leave_reports_svc.leave_summary_csv_rows(summary)], list(leave_reports_svc.LEAVE_SUMMARY_CSV_HEADERS), f"leave-summary-{month}.csv")
    summary["scope"] = scope; summary["options"] = _options(db, users)
    return summary


# ── attendance by month + absences by person ──────────────────────────────────
@router.get("/attendance")
def attendance(months: int = Query(6, ge=1, le=24), department_id: Optional[str] = None, manager_id: Optional[str] = None, format: Optional[str] = None,
               current: dict = Depends(require("leaves", "view", min_scope="team")), db: Session = Depends(get_db)):
    today = datetime.now(IST).date()
    first = today.replace(day=1)
    starts = []
    for i in range(months):
        y, m = first.year, first.month - i
        while m <= 0:
            m += 12; y -= 1
        starts.append(date(y, m, 1))
    start_all = starts[-1]; end_all = today
    scope, users = _people(db, current, department_id, manager_id)
    tracked_ids = [uid for uid, u in users.items() if u.attendance_tracked is not False] or ["-"]
    holidays = {h.date for h in db.query(Holiday).filter(Holiday.optional.is_(False), Holiday.date >= start_all, Holiday.date <= end_all).all()}
    rows = db.query(AttendanceDay).filter(AttendanceDay.user_id.in_(tracked_ids), AttendanceDay.day >= start_all, AttendanceDay.day <= end_all).all()
    closes = {m.month: m for m in db.query(AttendanceMonth).filter(AttendanceMonth.month.in_([s.strftime("%Y-%m") for s in starts])).all()}
    by_month: dict[str, dict] = {s.strftime("%Y-%m"): defaultdict(float) for s in starts}
    by_person: dict[str, dict] = {uid: defaultdict(float) for uid in users if uid in tracked_ids}
    for r in rows:
        mk = r.day.strftime("%Y-%m")
        c = by_month.get(mk)
        p = by_person.get(r.user_id)
        for tgt in (c, p):
            if tgt is None: continue
            if r.status == "present": tgt["present"] += 1
            elif r.status == "half_day": tgt["half"] += 1
            elif r.status == "absent":
                tgt["absent"] += 1
                if r.provisional: tgt["fixable"] += 1
            elif r.status in ("leave_paid", "leave_unpaid"): tgt["leave"] += 1
            if r.decided_by == "override": tgt["overrides"] += 1
    out_months = []
    for s in starts:
        mk = s.strftime("%Y-%m"); e = (date(s.year + (s.month // 12), (s.month % 12) + 1, 1) - timedelta(days=1))
        wd = sum(1 for i in range((min(e, today) - s).days + 1) if (s + timedelta(days=i)).weekday() < 5 and (s + timedelta(days=i)) not in holidays) if s <= today else 0
        c = by_month[mk]; owed = c["present"] + c["half"] + c["absent"]
        cl = closes.get(mk)
        out_months.append({"month": mk, "working": wd, "present": c["present"], "half": c["half"], "absent": c["absent"], "fixable": c["fixable"], "leave": c["leave"],
                           "overrides": c["overrides"], "present_pct": round(100 * (c["present"] + 0.5 * c["half"]) / owed) if owed else None,
                           "closed_at": getattr(cl, "closed_at", None) if cl and cl.status == "closed" else None})
    out_people = sorted([{"user_id": uid, "name": users[uid].name, "department": users[uid].department, "present": c["present"], "half": c["half"], "absent": c["absent"],
                          "fixable": c["fixable"], "leave": c["leave"], "present_pct": round(100 * (c["present"] + 0.5 * c["half"]) / (c["present"] + c["half"] + c["absent"])) if (c["present"] + c["half"] + c["absent"]) else None}
                         for uid, c in by_person.items()], key=lambda p: (-p["absent"], p["name"]))
    if format == "csv":
        return _csv([[p["name"], p["department"] or "", p["present"], p["half"], p["absent"], p["fixable"], p["leave"], p["present_pct"] if p["present_pct"] is not None else ""] for p in out_people],
                    ["Person", "Department", "Present", "Half days", "Absent", "Still fixable", "Leave days", "Present %"], f"attendance-{months}m.csv")
    return {"months": out_months, "people": out_people, "from": start_all, "to": end_all, "scope": scope, "generated_at": datetime.now(timezone.utc), "options": _options(db, users)}


# ── approvals by approver ─────────────────────────────────────────────────────
@router.get("/approvals")
def approvals(days: int = Query(90, ge=7, le=365), department_id: Optional[str] = None, manager_id: Optional[str] = None, format: Optional[str] = None,
              current: dict = Depends(require("leaves", "view", min_scope="team")), db: Session = Depends(get_db)):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    scope, users = _people(db, current, department_id, manager_id)
    reqs = db.query(LeaveRequest).filter(LeaveRequest.deleted_at.is_(None), LeaveRequest.user_id.in_(list(users) or ["-"]), LeaveRequest.created_at >= since).all()
    now = datetime.now(timezone.utc)
    per: dict[str, dict] = defaultdict(lambda: {"decided": 0, "hours": [], "over_48": 0, "pending": 0, "oldest_h": 0.0, "approved": 0, "rejected": 0})
    for r in reqs:
        a = r.l1_approver_id or "—"
        if r.status == "pending":
            h = (now - r.created_at).total_seconds() / 3600 if r.created_at else 0
            per[a]["pending"] += 1; per[a]["oldest_h"] = max(per[a]["oldest_h"], h)
            if h > 48: per[a]["over_48"] += 1
        elif r.status in ("approved", "rejected") and r.decided_at and r.created_at:
            h = max(0.0, (r.decided_at - r.created_at).total_seconds() / 3600)
            per[a]["decided"] += 1; per[a]["hours"].append(h); per[a][r.status] += 1
            if h > 48: per[a]["over_48"] += 1
    names = {u.id: u.name for u in db.query(User).filter(User.id.in_([k for k in per if k != "—"] or ["-"])).all()}
    rows = sorted([{"approver_id": k, "approver": names.get(k, "Unassigned"), "decided": v["decided"], "approved": v["approved"], "rejected": v["rejected"],
                    "median_h": round(median(v["hours"]), 1) if v["hours"] else None, "over_48": v["over_48"], "pending": v["pending"],
                    "oldest_h": round(v["oldest_h"], 1) if v["pending"] else None} for k, v in per.items()], key=lambda r: (-r["pending"], -r["decided"]))
    if format == "csv":
        return _csv([[r["approver"], r["decided"], r["approved"], r["rejected"], r["median_h"] or "", r["over_48"], r["pending"], r["oldest_h"] or ""] for r in rows],
                    ["Approver", "Decided", "Approved", "Rejected", "Median hours", "Over 48 h", "Pending", "Oldest pending (h)"], f"leave-approvals-{days}d.csv")
    all_hours = [h for v in per.values() for h in v["hours"]]
    return {"days": days, "rows": rows, "total": {"requests": len(reqs), "decided": sum(v["decided"] for v in per.values()), "pending": sum(v["pending"] for v in per.values()),
                                                 "median_h": round(median(all_hours), 1) if all_hours else None, "over_48": sum(v["over_48"] for v in per.values())},
            "scope": scope, "generated_at": datetime.now(timezone.utc), "options": _options(db, users)}
