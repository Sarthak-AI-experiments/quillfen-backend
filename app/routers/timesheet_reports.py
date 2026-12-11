"""Timesheets → Reports (2026-09-18).

People first: the page is about day-to-day activity, attendance and consistency —
not billing (Product owner: "Billable is nothing in our case"). Projects are only an
activity label. Days are the unit (full = 1, half = ½); hours are never shown.

Two endpoints share one filter vocabulary and one definitions block:
  GET /timesheets/reports/summary  — tiles, people scorecard, attendance mix,
                                     timing, turnaround by manager, weekly trend,
                                     projects (secondary), options for the filters
  GET /timesheets/reports/weeks    — the register: one row per person-week,
                                     presets, search, sort, paging, format=csv

Definitions (the page prints these):
  working day   weekday in range, not a non-optional holiday, not an approved
                full-day leave for that person; never after today
  updated day   at least one non-empty note dated that day
  missing day   a working day with no note
  same-day      note written within 1 working day of its date; late = 3–7 days
                after; backdated = more than 7 (same thresholds as the Audit tab)
  on time       week submitted by end of the Monday after the week ends (IST)
  turnaround    decided_at − submitted_at, in hours; over 48 h is flagged
  days          full = 1, half = ½; "approved" counts only weeks in the
                approved state, "logged" counts every saved day
  attendance    read from the nightly attendance record (present, half, leave,
                holiday, weekend, absent)

Everything is computed in Python over the scoped rows in one pass, so every
table agrees with every tile. Scope comes from the permission ladder, not from a
profile name: own → the caller, team → caller + reports, department, all.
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
from app.models.attendance import AttendanceDay
from app.models.leave import Holiday, LeaveRequest
from app.models.org import Department
from app.models.project import Project, ProjectMember
from app.models.timesheet import Timesheet, TimesheetEntry, TimesheetStep
from app.models.user import User
from app.services.timesheet import monday_of

router = APIRouter(prefix="/timesheets/reports", tags=["Timesheet reports"])
IST = ZoneInfo("Asia/Kolkata")
PRESETS = ("all", "awaiting", "late", "unsubmitted", "missing", "locked")
LATE_FROM, BACKDATED_FROM = 3, 8
OVER_HOURS = 48


# ── filters ───────────────────────────────────────────────────────────────────
def _common(
    from_: Optional[date] = Query(None, alias="from"), to: Optional[date] = None,
    user_id: Optional[str] = None, project_id: Optional[str] = None, department_id: Optional[str] = None,
    manager_id: Optional[str] = None, mine: bool = False,
) -> dict:
    today = datetime.now(IST).date()
    if not from_ and not to:
        from_, to = today.replace(day=1), today
    from_ = from_ or (to - timedelta(days=30))
    to = to or today
    if to < from_:
        raise HTTPException(400, "`to` is before `from`")
    if (to - from_).days > 400:
        raise HTTPException(400, "Pick a range of a year or less")
    return dict(from_=from_, to=to, user_id=user_id or None, project_id=project_id or None,
                department_id=department_id or None, manager_id=manager_id or None, mine=mine, today=today)


def _working_days_late(day: date, written) -> int:
    """Working days (Mon–Fri) strictly after `day`, up to the day `written` — the Audit tab's number."""
    wd = written.astimezone(IST).date() if isinstance(written, datetime) else written
    if wd is None or wd <= day:
        return 0
    n, d = 0, day + timedelta(days=1)
    while d <= wd:
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n


def _pct(n: float, d: float) -> Optional[int]:
    return round(100 * n / d) if d else None


def _med(vals: list) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return round(median(vals), 1) if vals else None


def _hours(a: Optional[datetime], b: Optional[datetime]) -> Optional[float]:
    if not a or not b:
        return None
    return round((b - a).total_seconds() / 3600, 1)


def _on_time(ts: Timesheet) -> Optional[bool]:
    """Submitted by end of the Monday after the week (IST). None = not submitted."""
    if not ts.submitted_at:
        return None
    deadline = ts.period_end + timedelta(days=1)
    return ts.submitted_at.astimezone(IST).date() <= deadline


# ── scope + population ────────────────────────────────────────────────────────
def _scope_ids(db: Session, current: dict) -> tuple[str, Optional[list[str]]]:
    """(scope, ids) — ids None means everyone."""
    if current.get("is_admin"):
        return "all", None
    scope = get_scope(db, current["id"], "timesheets", "view")
    me = current["id"]
    if scope == "all":
        return "all", None
    if scope == "department":
        u = db.get(User, me)
        if u and u.department_id:
            return "department", [x.id for x in db.query(User.id).filter(User.department_id == u.department_id).all()] or [me]
        scope = "team"
    if scope == "team":
        reports = [x.id for x in db.query(User.id).filter(or_(User.manager_id == me, User.secondary_manager_id == me)).all()]
        return "team", [me, *reports]
    return "own", [me]


def _load(db: Session, current: dict, f: dict) -> dict:
    """One pass: the scoped people, their notes, day credits, weeks, attendance and leave in range."""
    scope, ids = _scope_ids(db, current)
    if f["mine"]:
        ids = [current["id"]]
    if f["user_id"]:
        ids = [f["user_id"]] if (ids is None or f["user_id"] in ids) else []
    from_, to, today = f["from_"], f["to"], f["today"]
    until = min(to, today)

    # population: active people who are on an active project or have a week in range
    uq = db.query(User).filter(User.active.is_(True))
    if ids is not None:
        uq = uq.filter(User.id.in_(ids or ["-"]))
    if f["department_id"]:
        uq = uq.filter(User.department_id == f["department_id"])
    if f["manager_id"]:
        uq = uq.filter(or_(User.manager_id == f["manager_id"], User.secondary_manager_id == f["manager_id"]))
    users = {u.id: u for u in uq.all()}
    on_project = {m.user_id for m in db.query(ProjectMember.user_id).join(Project, Project.id == ProjectMember.project_id)
                  .filter(Project.status == "active", Project.deleted_at.is_(None), ProjectMember.user_id.in_(list(users) or ["-"])).all()}
    if f["project_id"]:
        on_project = {m.user_id for m in db.query(ProjectMember.user_id).filter(ProjectMember.project_id == f["project_id"], ProjectMember.user_id.in_(list(users) or ["-"])).all()}
    ts_rows = (db.query(Timesheet).filter(Timesheet.deleted_at.is_(None), Timesheet.user_id.in_(list(users) or ["-"]),
                                          Timesheet.period_start <= to, Timesheet.period_end >= from_).all())
    # a week counts as "theirs" once it holds a day credit or left draft — opening My Timesheet creates an empty
    # draft, and that alone must not put an admin or a visitor on the scorecard
    with_week = {t.user_id for t in ts_rows if t.status != "draft" or (t.total_days or 0) > 0}
    if scope == "own":
        keep = set(users)                       # a member always sees themselves
    else:
        keep = (on_project | with_week) if not f["project_id"] else on_project
    users = {k: v for k, v in users.items() if k in keep}
    uids = list(users) or ["-"]
    ts_rows = [t for t in ts_rows if t.user_id in users]
    ts_by_id = {t.id: t for t in ts_rows}

    # holidays + approved full-day leave → per-person working days
    holidays = {h.date for h in db.query(Holiday.date).filter(Holiday.optional.is_(False), Holiday.date >= from_, Holiday.date <= to).all()}
    leave_days: dict[str, set[date]] = defaultdict(set)
    for lr in db.query(LeaveRequest).filter(LeaveRequest.status == "approved", LeaveRequest.user_id.in_(uids),
                                             LeaveRequest.start_date <= until, LeaveRequest.end_date >= from_).all():
        if lr.half_day:
            continue
        d = max(lr.start_date, from_)
        while d <= min(lr.end_date, until):
            leave_days[lr.user_id].add(d); d += timedelta(days=1)

    def working_days(uid: str, a: date, b: date) -> list[date]:
        out, d = [], a
        while d <= b:
            if d.weekday() < 5 and d not in holidays and d not in leave_days[uid]:
                out.append(d)
            d += timedelta(days=1)
        return out

    # entries in range (notes + day credits)
    eq = (db.query(TimesheetEntry, Timesheet.user_id, Timesheet.status)
          .join(Timesheet, Timesheet.id == TimesheetEntry.timesheet_id)
          .filter(Timesheet.deleted_at.is_(None), Timesheet.user_id.in_(uids), TimesheetEntry.date >= from_, TimesheetEntry.date <= to))
    if f["project_id"]:
        eq = eq.filter(TimesheetEntry.project_id == f["project_id"])
    entries = eq.all()
    noted: dict[str, set[date]] = defaultdict(set)
    notes: dict[str, list[dict]] = defaultdict(list)
    day_type: dict[tuple[str, date], str] = {}
    day_projects: dict[tuple[str, date], set[str]] = defaultdict(set)
    day_status: dict[tuple[str, date], str] = {}
    for e, uid, status in entries:
        key = (uid, e.date)
        if e.note and e.note.strip():
            noted[uid].add(e.date)
            notes[uid].append({"date": e.date, "created_at": e.created_at, "project_id": e.project_id, "lag": _working_days_late(e.date, e.created_at)})
        if e.day_type in ("full", "half"):
            day_type[key] = e.day_type
            day_projects[key].add(e.project_id)
            day_status[key] = status

    # attendance record in range
    att: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for a in db.query(AttendanceDay).filter(AttendanceDay.user_id.in_(uids), AttendanceDay.day >= from_, AttendanceDay.day <= until).all():
        att[a.user_id][a.status] += 1

    return dict(scope=scope, users=users, ts_rows=ts_rows, ts_by_id=ts_by_id, holidays=holidays, leave_days=leave_days,
                working_days=working_days, noted=noted, notes=notes, day_type=day_type, day_projects=day_projects,
                day_status=day_status, att=att, from_=from_, to=to, until=until, today=today)


def _person(L: dict, uid: str) -> dict:
    """The definitions block for one person over the range."""
    wd = L["working_days"](uid, L["from_"], L["until"])
    noted = L["noted"][uid]
    updated = [d for d in wd if d in noted]
    missing = [d for d in wd if d not in noted]
    ns = L["notes"][uid]
    same = sum(1 for n in ns if n["lag"] <= 1)
    late = sum(1 for n in ns if LATE_FROM <= n["lag"] < BACKDATED_FROM)
    back = sum(1 for n in ns if n["lag"] >= BACKDATED_FROM)
    credits_logged = credits_approved = 0.0
    full = half = 0
    per_project: dict[str, float] = defaultdict(float)
    for (u, d), t in L["day_type"].items():
        if u != uid:
            continue
        c = 1.0 if t == "full" else 0.5
        credits_logged += c
        if t == "full":
            full += 1
        else:
            half += 1
        if L["day_status"].get((u, d)) == "approved":
            credits_approved += c
        ps = L["day_projects"][(u, d)] or {None}
        for p in ps:
            per_project[p] += c / len(ps)
    a = L["att"][uid]
    my_weeks = [t for t in L["ts_rows"] if t.user_id == uid]
    closed = [t for t in my_weeks if t.period_end < L["today"]]
    on_time = sum(1 for t in closed if _on_time(t))
    return {
        "working_days": len(wd), "updated": len(updated), "missing": len(missing), "missing_dates": [d.isoformat() for d in missing],
        "closed_weeks": len(closed), "on_time": on_time, "on_time_pct": _pct(on_time, len(closed)),
        "awaiting": sum(1 for t in my_weeks if t.status == "submitted"),
        "unsubmitted": sum(1 for t in closed if t.status in ("draft", "returned", "rejected")),
        "notes": len(ns), "same_day_pct": _pct(same, len(ns)), "median_lag": _med([n["lag"] for n in ns]), "late": late, "backdated": back,
        "days_logged": credits_logged, "days_approved": credits_approved, "full": full, "half": half,
        "by_project": {k: round(v, 1) for k, v in per_project.items() if k},
        "attendance": {"present": a.get("present", 0), "half": a.get("half_day", 0), "leave": a.get("leave_paid", 0) + a.get("leave_unpaid", 0),
                       "absent": a.get("absent", 0), "holiday": a.get("holiday", 0)},
    }


def _calendar(L: dict, uid: str) -> list[dict]:
    """Day states for the member's calendar: weekend · holiday · leave · updated (full/half) · missing · future."""
    out, d = [], L["from_"]
    while d <= L["to"]:
        if d.weekday() >= 5:
            st = "weekend"
        elif d in L["holidays"]:
            st = "holiday"
        elif d in L["leave_days"][uid]:
            st = "leave"
        elif d > L["today"]:
            st = "future"
        elif d in L["noted"][uid]:
            st = "half" if L["day_type"].get((uid, d)) == "half" else "updated"
        else:
            st = "missing"
        out.append({"date": d.isoformat(), "state": st}); d += timedelta(days=1)
    return out


def _week(L: dict, ts: Timesheet) -> dict:
    uid = ts.user_id
    wd = L["working_days"](uid, max(ts.period_start, L["from_"]), min(ts.period_end, L["until"])) if ts.period_start <= L["until"] else []
    noted = L["noted"][uid]
    missing = [d for d in wd if d not in noted]
    closed = ts.period_end < L["today"]
    on_time = _on_time(ts)
    return {
        "id": ts.id, "user_id": uid, "period_start": ts.period_start.isoformat(), "period_end": ts.period_end.isoformat(),
        "status": ts.status, "locked": bool(ts.locked), "days": round(ts.total_days or 0, 1), "expected": len(wd),
        "submitted_at": ts.submitted_at, "decided_at": ts.decided_at, "approver_id": ts.approver_id,
        "turnaround_h": _hours(ts.submitted_at, ts.decided_at) if ts.status in ("approved", "rejected", "returned") else None,
        "waiting_h": _hours(ts.submitted_at, datetime.now(timezone.utc)) if ts.status == "submitted" else None,
        "on_time": on_time, "closed": closed, "unsubmitted": closed and ts.status in ("draft", "returned", "rejected"),
        "missing_dates": [d.isoformat() for d in missing],
    }


# ── summary ───────────────────────────────────────────────────────────────────
@router.get("/summary")
def summary(f: dict = Depends(_common), current: dict = Depends(require("timesheets", "view")), db: Session = Depends(get_db)):
    L = _load(db, current, f)
    users = L["users"]
    people = []
    for uid, u in users.items():
        p = _person(L, uid)
        p.update({"user_id": uid, "name": u.name, "department": u.department, "manager_id": u.manager_id, "designation": u.designation})
        if len(users) == 1:
            p["calendar"] = _calendar(L, uid)
        people.append(p)
    weeks = [_week(L, t) for t in L["ts_rows"]]
    closed = [w for w in weeks if w["closed"]]
    on_time = [w for w in closed if w["on_time"]]
    awaiting = [w for w in weeks if w["status"] == "submitted"]
    over = [w for w in weeks if (w["turnaround_h"] or 0) > OVER_HOURS or (w["waiting_h"] or 0) > OVER_HOURS]
    all_notes = [n for uid in users for n in L["notes"][uid]]

    total = {
        "people": len(people),
        "working_days": sum(p["working_days"] for p in people), "updated": sum(p["updated"] for p in people),
        "missing": sum(p["missing"] for p in people), "notes": len(all_notes),
        "same_day_pct": _pct(sum(1 for n in all_notes if n["lag"] <= 1), len(all_notes)), "median_lag": _med([n["lag"] for n in all_notes]),
        "late": sum(p["late"] for p in people), "backdated": sum(p["backdated"] for p in people),
        "closed_weeks": len(closed), "on_time": len(on_time), "on_time_pct": _pct(len(on_time), len(closed)),
        "unsubmitted": sum(1 for w in closed if w["unsubmitted"]), "awaiting": len(awaiting),
        "awaiting_oldest_h": max([w["waiting_h"] or 0 for w in awaiting], default=None),
        "over_48": len(over), "locked": sum(1 for w in weeks if w["locked"]),
        "days_logged": round(sum(p["days_logged"] for p in people), 1), "days_approved": round(sum(p["days_approved"] for p in people), 1),
        "full": sum(p["full"] for p in people), "half": sum(p["half"] for p in people),
        "attendance": {k: sum(p["attendance"][k] for p in people) for k in ("present", "half", "leave", "absent", "holiday")},
        "turnaround_median_h": _med([w["turnaround_h"] for w in weeks]),
    }
    # people who could not have written a note yet stay in the list — a quiet week is a quiet week
    people.sort(key=lambda p: (-p["missing"], p["name"]))

    # timing: when notes get written (IST)
    by_hour, by_wd = [0] * 24, [0] * 7
    for n in all_notes:
        if n["created_at"]:
            t = n["created_at"].astimezone(IST); by_hour[t.hour] += 1; by_wd[t.weekday()] += 1

    # turnaround by manager (decided in range, by the stamped approver)
    mgr: dict[str, dict] = defaultdict(lambda: {"decided": 0, "hours": [], "over_48": 0, "pending": 0, "returned": 0})
    for w in weeks:
        a = w["approver_id"]
        if not a:
            continue
        if w["status"] == "submitted":
            mgr[a]["pending"] += 1
            if (w["waiting_h"] or 0) > OVER_HOURS:
                mgr[a]["over_48"] += 1
        elif w["turnaround_h"] is not None:
            mgr[a]["decided"] += 1; mgr[a]["hours"].append(w["turnaround_h"])
            if w["turnaround_h"] > OVER_HOURS:
                mgr[a]["over_48"] += 1
    ts_ids = list(L["ts_by_id"]) or ["-"]
    for s in db.query(TimesheetStep).filter(TimesheetStep.timesheet_id.in_(ts_ids), TimesheetStep.step == "returned").all():
        if s.actor_id:
            mgr[s.actor_id]["returned"] += 1
    names = {u.id: u.name for u in db.query(User).filter(User.id.in_(list(mgr) or ["-"])).all()}
    managers = sorted([{"manager_id": k, "manager": names.get(k, "—"), "decided": v["decided"], "median_h": _med(v["hours"]),
                        "over_48": v["over_48"], "pending": v["pending"], "returned": v["returned"]} for k, v in mgr.items()],
                      key=lambda r: (-(r["pending"] + r["decided"]), r["manager"]))

    # weekly trend: last 8 weeks up to `until`, % of working days updated across the population
    trend = []
    wk = monday_of(L["until"])
    for i in range(7, -1, -1):
        a = wk - timedelta(weeks=i); b = min(a + timedelta(days=6), L["until"])
        if b < L["from_"] - timedelta(weeks=8):
            continue
        exp = upd = 0
        for uid in users:
            wds = L["working_days"](uid, a, b) if a <= b else []
            exp += len(wds); upd += sum(1 for d in wds if d in L["noted"][uid])
        trend.append({"week_start": a.isoformat(), "expected": exp, "updated": upd, "pct": _pct(upd, exp), "open": b >= L["today"] - timedelta(days=0) and a + timedelta(days=6) >= L["today"]})

    # projects — secondary: where the days went
    proj: dict[str, dict] = defaultdict(lambda: {"days": 0.0, "days_approved": 0.0, "people": set()})
    for (uid, d), ps in L["day_projects"].items():
        c = 1.0 if L["day_type"][(uid, d)] == "full" else 0.5
        for p in ps:
            proj[p]["days"] += c / len(ps); proj[p]["people"].add(uid)
            if L["day_status"].get((uid, d)) == "approved":
                proj[p]["days_approved"] += c / len(ps)
    pmeta = {p.id: p for p in db.query(Project).filter(Project.id.in_(list(proj) or ["-"])).all()}
    all_days = sum(v["days"] for v in proj.values())
    projects = sorted([{"project_id": k, "code": pmeta[k].code if k in pmeta else None, "name": pmeta[k].name if k in pmeta else "—",
                        "days": round(v["days"], 1), "days_approved": round(v["days_approved"], 1), "people": len(v["people"]),
                        "share_pct": _pct(v["days"], all_days)} for k, v in proj.items()], key=lambda r: -r["days"])

    # options for the filter row (everyone the caller may see)
    scope, ids = _scope_ids(db, current)
    oq = db.query(User).filter(User.active.is_(True))
    if ids is not None:
        oq = oq.filter(User.id.in_(ids or ["-"]))
    opt_people = [{"id": u.id, "name": u.name} for u in oq.order_by(User.name).all()]
    mgr_ids = {u.manager_id for u in oq.all() if u.manager_id}
    opt_managers = [{"id": u.id, "name": u.name} for u in db.query(User).filter(User.id.in_(list(mgr_ids) or ["-"])).order_by(User.name).all()]
    opt_depts = [{"id": d.id, "name": d.name} for d in db.query(Department).order_by(Department.name).all()]
    opt_projects = [{"id": p.id, "name": p.name, "code": p.code} for p in db.query(Project).filter(Project.deleted_at.is_(None), Project.status == "active").order_by(Project.name).all()]

    return {"generated_at": datetime.now(timezone.utc), "scope": scope, "from": L["from_"], "to": L["to"], "until": L["until"],
            "total": total, "people": people, "timing": {"by_hour_ist": by_hour, "by_weekday": by_wd, "nudge_hour": 18},
            "managers": managers, "trend": trend, "projects": projects,
            "options": {"people": opt_people, "managers": opt_managers, "departments": opt_depts, "projects": opt_projects}}


# ── weeks register ────────────────────────────────────────────────────────────
SORTABLE = {"period_start", "name", "status", "days", "expected", "submitted_at", "decided_at", "turnaround_h", "missing"}
CSV_COLUMNS = [("name", "Person"), ("department", "Department"), ("manager", "Manager"), ("period_start", "Week start"), ("period_end", "Week end"),
               ("status", "Status"), ("days", "Days"), ("expected", "Expected"), ("submitted_at", "Submitted"), ("on_time", "On time"),
               ("decided_at", "Decided"), ("turnaround_h", "Turnaround (h)"), ("missing", "Missing days"), ("missing_dates", "Missing dates"), ("locked", "Locked")]


@router.get("/weeks")
def weeks(f: dict = Depends(_common), preset: str = "all", q: Optional[str] = None, sort: str = "period_start", desc: bool = True,
          page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=500), format: Optional[str] = None,
          current: dict = Depends(require("timesheets", "view")), db: Session = Depends(get_db)):
    if preset not in PRESETS:
        raise HTTPException(400, f"preset must be one of {', '.join(PRESETS)}")
    L = _load(db, current, f)
    users = L["users"]
    mgr_names = {u.id: u.name for u in db.query(User).filter(User.id.in_(list({x.manager_id for x in users.values() if x.manager_id}) or ["-"])).all()}
    rows = []
    for t in L["ts_rows"]:
        w = _week(L, t); u = users[t.user_id]
        w.update({"name": u.name, "department": u.department, "manager": mgr_names.get(u.manager_id), "missing": len(w["missing_dates"])})
        rows.append(w)
    if preset == "awaiting":
        rows = [r for r in rows if r["status"] == "submitted"]
    elif preset == "late":
        rows = [r for r in rows if r["on_time"] is False]
    elif preset == "unsubmitted":
        rows = [r for r in rows if r["unsubmitted"]]
    elif preset == "missing":
        rows = [r for r in rows if r["missing"] > 0]
    elif preset == "locked":
        rows = [r for r in rows if r["locked"]]
    if q:
        ql = q.strip().lower()
        rows = [r for r in rows if ql in (r["name"] or "").lower() or ql in (r["department"] or "").lower()]
    key = sort if sort in SORTABLE else "period_start"
    rows.sort(key=lambda r: ((r.get(key) is None), r.get(key) if r.get(key) is not None else 0), reverse=False)
    if desc:
        present = [r for r in rows if r.get(key) is not None]; absent = [r for r in rows if r.get(key) is None]
        rows = list(reversed(present)) + absent
    if format == "csv":
        buf = io.StringIO(); wr = csv.writer(buf); wr.writerow([label for _, label in CSV_COLUMNS])
        for r in rows[:5000]:
            wr.writerow([("; ".join(r[k]) if k == "missing_dates" else (r[k].isoformat() if isinstance(r[k], datetime) else r[k])) for k, _ in CSV_COLUMNS])
        stamp = datetime.now(IST).strftime("%Y%m%d-%H%M")
        return PlainTextResponse(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="timesheets-{preset}-{stamp}.csv"'})
    total = len(rows)
    start = (page - 1) * page_size
    return {"total": total, "page": page, "page_size": page_size, "rows": rows[start:start + page_size]}
