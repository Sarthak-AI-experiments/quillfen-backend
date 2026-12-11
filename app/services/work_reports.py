"""Monthly work reports — collect, snapshot, regenerate.

Reads what each employee already recorded in the four work modules and turns a
calendar month (IST) of it into one report per person. Nothing is typed in
twice and nothing is inferred: every line in a report points at a real row.

Where each section comes from, and who it is credited to:

  Timesheets     timesheet_entries of the person's weekly timesheets dated in
                 the month. Same definitions as Timesheets → Reports: a day is
                 Full (1) or Half (½); a working day is a weekday that is not a
                 non-optional holiday or an approved full-day leave; a day is
                 "updated" when it has a non-empty note. Hours are the stored
                 entry hours (derived from the day type: 8 / 4).
  Requirements   job_descriptions where the person is the recruiter
                 (assigned_to), the handler, or a co-recruiter, that were open
                 at some point in the month; plus the profiles they submitted
                 (jd_assignments.submitted_by_id) and placements of those
                 profiles decided in the month.
  Deployments    deployments where the person is the RM owner or creator and
                 that were live in the month, plus the check-ins they wrote;
                 and, separately, deployments OF the person (an employee
                 placed at a client through the candidate record linked to
                 their user).
  AI Screener    screening sessions they invited (created_by_id), created in
                 the month — the rows AI Screener → Reports counts, with its
                 test-account exclusion; practice calls are left out. Plus the
                 screening decisions they recorded in the month.

Statuses (requirement open/filled, deployment active, decision) are read when
the report is generated; `as_of` says when. Carried-forward work is whatever
was still open at that moment.

Idempotency: (user_id, month) is unique; generate_month takes a per-month
advisory lock, creates what is missing and rebuilds only snapshots that are
still with the employee (generated / rejected). Submitted, resubmitted and
approved reports are never rewritten here.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, text
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.company import Company
from app.models.deployment import Deployment, DeploymentCheckin
from app.models.interview import InterviewReport
from app.models.jd import JDAssignment, JDRecruiter, JobDescription
from app.models.leave import Holiday, LeaveRequest
from app.models.permission import Profile
from app.models.project import Project
from app.models.screening import ScreeningSession
from app.models.timesheet import Timesheet, TimesheetEntry
from app.models.timesheet_summary import TimesheetMonthSummary
from app.models.user import User
from app.models.work_report import (
    MonthlyWorkReport, MonthlyWorkReportEvent, REFRESHABLE_STATUSES, WorkReportActivity,
)
from app.services.timesheet_summaries import (
    canonical as canonical_entries, fingerprint as ts_fingerprint, serialize as ts_serialize,
)

log = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
SCHEMA_VERSION = 1
NOTE_MAX = 2000
OPEN_SUBMISSION = ("submitted", "interviewing", "offered")
ACTIVE_SUBMISSION = OPEN_SUBMISSION + ("placed",)
SCREEN_LOST = ("expired", "cancelled", "abandoned", "inconclusive")
WORKING_STAGES = ("active", "offboarding")
LEFT_STAGES = ("offboarding", "alumni", "terminated")


# ── calendar ──────────────────────────────────────────────────────────────────
def ist_today() -> date:
    return datetime.now(IST).date()


def parse_month(s: str) -> date:
    """'2026-10' (or any ISO date in that month) → date(2026, 10, 1)."""
    try:
        d = date.fromisoformat(s if len(s) > 7 else f"{s}-01")
    except ValueError:
        raise ValueError("month must look like YYYY-MM")
    return d.replace(day=1)


def month_end(start: date) -> date:
    return (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def previous_month(today: Optional[date] = None) -> date:
    t = today or ist_today()
    return (t.replace(day=1) - timedelta(days=1)).replace(day=1)


def _ist(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=IST)


def _iso(v):
    return v.isoformat() if isinstance(v, (date, datetime)) else v


def _days(a: date, b: date) -> Iterable[date]:
    d = a
    while d <= b:
        yield d
        d += timedelta(days=1)


# ── population ────────────────────────────────────────────────────────────────
def _people(db: Session, start: date, end: date, user_ids: Optional[list[str]]) -> dict[str, User]:
    """Non-candidate users who could have worked in the month (hire/exit window)."""
    cand_profiles = [p.id for p in db.query(Profile.id).filter(Profile.name == "Candidate").all()]
    q = db.query(User).filter(
        or_(User.hire_date.is_(None), User.hire_date <= end),
        or_(User.exit_date.is_(None), User.exit_date >= start),
        ~User.lifecycle_stage.in_(("candidate", "rejected", "withdrawn", "dropped")),
    )
    if cand_profiles:
        q = q.filter(or_(User.profile_id.is_(None), ~User.profile_id.in_(cand_profiles)))
    if user_ids is not None:
        q = q.filter(User.id.in_(user_ids or ["-"]))
    return {u.id: u for u in q.all()}


def _expected(u: User, start: date) -> bool:
    """Should this person have a report even with no recorded activity?"""
    if u.active and (u.lifecycle_stage or "active") in WORKING_STAGES:
        return True
    return bool(u.exit_date and u.exit_date >= start and u.lifecycle_stage in LEFT_STAGES)


# ── timesheets ────────────────────────────────────────────────────────────────
def _timesheets(db: Session, uids: list[str], users: dict[str, User], start: date, end: date, until: date) -> dict:
    holidays = {h.date for h in db.query(Holiday.date).filter(
        Holiday.optional.is_(False), Holiday.date >= start, Holiday.date <= end).all()}
    leave: dict[str, set[date]] = defaultdict(set)
    for lr in db.query(LeaveRequest).filter(
        LeaveRequest.status == "approved", LeaveRequest.user_id.in_(uids),
        LeaveRequest.start_date <= end, LeaveRequest.end_date >= start,
    ).all():
        if lr.half_day:
            continue
        for d in _days(max(lr.start_date, start), min(lr.end_date, end)):
            leave[lr.user_id].add(d)

    rows = (
        db.query(TimesheetEntry.date, TimesheetEntry.day_type, TimesheetEntry.hours, TimesheetEntry.note,
                 TimesheetEntry.project_id, Timesheet.user_id, Timesheet.status, Project.name, Project.code)
        .join(Timesheet, Timesheet.id == TimesheetEntry.timesheet_id)
        .join(Project, Project.id == TimesheetEntry.project_id)
        .filter(Timesheet.deleted_at.is_(None), Timesheet.user_id.in_(uids),
                TimesheetEntry.date >= start, TimesheetEntry.date <= end)
        .order_by(TimesheetEntry.date)
        .all()
    )
    days: dict[str, dict[date, dict]] = defaultdict(dict)
    for r in rows:
        note = (r.note or "").strip()
        if not note and r.day_type not in ("full", "half") and not r.hours:
            continue  # an untouched grid cell
        day = days[r.user_id].setdefault(r.date, {"day_type": None, "hours": 0.0, "projects": {}, "notes": [], "entries": []})
        day["entries"].append({"date": r.date.isoformat(), "project": r.name, "day_type": r.day_type, "hours": r.hours, "note": note})
        if r.day_type in ("full", "half"):
            day["day_type"] = r.day_type
        day["hours"] += float(r.hours or 0)
        day["projects"][r.project_id] = r.name
        if note and note not in day["notes"]:
            day["notes"].append(note)

    # Stored AI month summaries — attached as they are, flagged stale when the
    # month's entries no longer match what the summary was written from.
    sums = {x.user_id: x for x in db.query(TimesheetMonthSummary).filter(
        TimesheetMonthSummary.user_id.in_(uids), TimesheetMonthSummary.month == start).all()}

    weeks: dict[str, list] = defaultdict(list)
    for t in db.query(Timesheet).filter(
        Timesheet.deleted_at.is_(None), Timesheet.user_id.in_(uids),
        Timesheet.period_start <= end, Timesheet.period_end >= start,
    ).order_by(Timesheet.period_start).all():
        weeks[t.user_id].append(t)

    out = {}
    for uid in uids:
        u = users[uid]
        a = max(start, u.hire_date) if u.hire_date else start
        b = min(until, u.exit_date) if u.exit_date else until
        working = [d for d in _days(a, b) if d.weekday() < 5 and d not in holidays and d not in leave[uid]]
        mine = days.get(uid, {})
        noted = {d for d, v in mine.items() if v["notes"]}
        full = sum(1 for v in mine.values() if v["day_type"] == "full")
        half = sum(1 for v in mine.values() if v["day_type"] == "half")
        by_project: dict[str, dict] = {}
        for v in mine.values():
            credit = 1.0 if v["day_type"] == "full" else 0.5 if v["day_type"] == "half" else 0.0
            share = credit / max(1, len(v["projects"]))
            for pid, name in v["projects"].items():
                p = by_project.setdefault(pid, {"project_id": pid, "name": name, "days": 0.0})
                p["days"] += share
        tracked = bool(u.attendance_tracked)
        missing = [d for d in working if d not in noted] if tracked else []
        out[uid] = {
            "tracked": tracked,
            "working_days": len(working),
            "days_recorded": len(mine),
            "days_logged": full + half * 0.5,
            "full": full, "half": half,
            "hours": round(sum(v["hours"] for v in mine.values()), 1),
            "notes": len(noted),
            "missing_dates": [d.isoformat() for d in missing],
            "by_project": sorted(({**p, "days": round(p["days"], 1)} for p in by_project.values()), key=lambda p: -p["days"]),
            "weeks": [{
                "id": t.id, "period_start": t.period_start.isoformat(), "period_end": t.period_end.isoformat(),
                "status": t.status, "locked": bool(t.locked), "days": round(t.total_days or 0, 1),
                "submitted_at": _iso(t.submitted_at), "decided_at": _iso(t.decided_at),
            } for t in weeks.get(uid, [])],
            "days": [{
                "date": d.isoformat(), "day_type": v["day_type"], "hours": round(v["hours"], 1),
                "projects": list(v["projects"].values()),
                "note": "\n\n".join(v["notes"])[:NOTE_MAX] or None,
            } for d, v in sorted(mine.items())],
        }
        x = sums.get(uid)
        month_rows = canonical_entries([e for v in mine.values() for e in v["entries"]])
        out[uid]["ai_summary"] = (ts_serialize(x, stale=x.source_fingerprint != ts_fingerprint(month_rows))
                                  if x and any(e["note"] for e in month_rows) else None)
    return out


# ── requirements ──────────────────────────────────────────────────────────────
def _requirements(db: Session, uids: list[str], t0: datetime, t1: datetime) -> dict:
    co = db.query(JDRecruiter.jd_id, JDRecruiter.user_id).filter(JDRecruiter.user_id.in_(uids)).all()
    roles: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))  # jd -> uid -> roles
    for jd_id, uid in co:
        roles[jd_id][uid].add("co-recruiter")

    A = JDAssignment
    subs = (db.query(A).filter(A.deleted_at.is_(None), A.submitted_by_id.in_(uids),
                               A.submitted_at >= t0, A.submitted_at < t1)
            .order_by(A.submitted_at).all())
    placed = (db.query(A).filter(A.deleted_at.is_(None), A.submitted_by_id.in_(uids), A.status == "placed",
                                 A.decided_at >= t0, A.decided_at < t1).all())

    J = JobDescription
    jd_rows = db.query(J).filter(
        J.deleted_at.is_(None), J.created_at < t1,
        or_(J.assigned_to_user_id.in_(uids), J.handler_user_id.in_(uids), J.id.in_(list(roles) or ["-"])),
    ).all()
    sub_jd_ids = {s.jd_id for s in subs} | {p.jd_id for p in placed}
    jds = {j.id: j for j in jd_rows}
    missing_jds = sub_jd_ids - set(jds)
    if missing_jds:
        jds.update({j.id: j for j in db.query(J).filter(J.id.in_(list(missing_jds))).all()})
    for j in jds.values():
        if j.assigned_to_user_id in uids:
            roles[j.id][j.assigned_to_user_id].add("recruiter")
        if j.handler_user_id in uids:
            roles[j.id][j.handler_user_id].add("handler")

    # Every live profile on these requirements, whoever submitted it — what
    # tells "being worked" apart from "nothing sent yet".
    live = defaultdict(int)
    for (jd_id,) in db.query(A.jd_id).filter(A.deleted_at.is_(None), A.jd_id.in_(list(jds) or ["-"]),
                                             A.status.in_(ACTIVE_SUBMISSION)).all():
        live[jd_id] += 1

    clients = {c.id: c.name for c in db.query(Company.id, Company.name).filter(
        Company.id.in_([j.client_company_id for j in jds.values() if j.client_company_id] or ["-"])).all()}
    cand_ids = {s.candidate_id for s in subs} | {p.candidate_id for p in placed}
    cands = {c.id: c.full_name for c in db.query(Candidate.id, Candidate.full_name).filter(
        Candidate.id.in_(list(cand_ids) or ["-"])).all()}

    subs_by = defaultdict(list)
    for s in subs:
        subs_by[s.submitted_by_id].append(s)
    placed_by = defaultdict(list)
    for p in placed:
        placed_by[p.submitted_by_id].append(p)

    def category(j: JobDescription) -> str:
        if j.status == "filled":
            return "completed"
        if j.status == "cancelled":
            return "cancelled"
        if j.status == "open" and live[j.id]:
            return "in_progress"
        return "pending"  # open with no live profile, or on hold

    out = {}
    for uid in uids:
        my_subs = subs_by.get(uid, [])
        my_placed = placed_by.get(uid, [])
        touched = {s.jd_id for s in my_subs} | {p.jd_id for p in my_placed}
        items = []
        for j in jds.values():
            r = set(roles[j.id].get(uid, set()))
            if j.id in touched and not r:
                r.add("contributor")
            if not r:
                continue
            # closed before the month began and not worked in it → not this month's work
            if j.status in ("filled", "cancelled") and j.updated_at and j.updated_at < t0 and j.id not in touched:
                continue
            assigned_at = j.assigned_at or (j.created_at if "recruiter" in r else None)
            items.append({
                "id": j.id, "code": j.code, "title": j.title,
                "client": clients.get(j.client_company_id), "roles": sorted(r),
                "status": j.status, "category": category(j), "priority": j.priority,
                "positions": j.positions, "due_date": _iso(j.due_date),
                "created_at": _iso(j.created_at),
                "assigned_at": _iso(assigned_at),
                "assigned_in_month": bool(assigned_at and t0 <= assigned_at < t1 and "recruiter" in r),
                "submitted_in_month": sum(1 for s in my_subs if s.jd_id == j.id),
                "placed_in_month": sum(1 for p in my_placed if p.jd_id == j.id),
            })
        items.sort(key=lambda x: ({"in_progress": 0, "pending": 1, "completed": 2, "cancelled": 3}[x["category"]], x["code"]))
        by_status = defaultdict(int)
        for s in my_subs:
            by_status[s.status] += 1
        out[uid] = {
            "items": items,
            "counts": {
                "handled": len(items),
                "assigned_in_month": sum(1 for i in items if i["assigned_in_month"]),
                "completed": sum(1 for i in items if i["category"] == "completed"),
                "in_progress": sum(1 for i in items if i["category"] == "in_progress"),
                "pending": sum(1 for i in items if i["category"] == "pending"),
                "cancelled": sum(1 for i in items if i["category"] == "cancelled"),
                "submitted": len(my_subs),
                "placed": len(my_placed),
                "submissions_by_status": dict(by_status),
            },
            "submissions": [{
                "id": s.id, "jd_code": jds[s.jd_id].code if s.jd_id in jds else None,
                "jd_title": jds[s.jd_id].title if s.jd_id in jds else None,
                "candidate": cands.get(s.candidate_id), "status": s.status,
                "submitted_at": _iso(s.submitted_at), "decided_at": _iso(s.decided_at),
            } for s in my_subs],
            "placements": [{
                "id": p.id, "jd_code": jds[p.jd_id].code if p.jd_id in jds else None,
                "jd_title": jds[p.jd_id].title if p.jd_id in jds else None,
                "candidate": cands.get(p.candidate_id), "decided_at": _iso(p.decided_at),
            } for p in my_placed],
        }
    return out


# ── deployments ───────────────────────────────────────────────────────────────
def _deployments(db: Session, uids: list[str], start: date, end: date, t0: datetime, t1: datetime) -> dict:
    D, C = Deployment, DeploymentCheckin
    checkins = (db.query(C).filter(C.created_by_id.in_(uids), C.checkin_date >= start, C.checkin_date <= end)
                .order_by(C.checkin_date).all())
    live_in_month = and_(
        D.created_at < t1,
        or_(D.created_at >= t0, D.status.in_(("pending", "active")), D.billing_end >= start,
            and_(D.billing_end.is_(None), D.updated_at >= t0)),
    )
    own_cands = {c.id: c.user_id for c in db.query(Candidate.id, Candidate.user_id).filter(Candidate.user_id.in_(uids)).all()}
    deps = db.query(D).filter(
        D.deleted_at.is_(None),
        or_(and_(or_(D.rm_owner_id.in_(uids), D.created_by_id.in_(uids)), live_in_month),
            D.id.in_([c.deployment_id for c in checkins] or ["-"]),
            and_(D.candidate_id.in_(list(own_cands) or ["-"]), live_in_month)),
    ).all()
    by_id = {d.id: d for d in deps}
    jd_ids = {d.jd_id for d in deps if d.jd_id}
    jds = {j.id: j for j in db.query(JobDescription.id, JobDescription.code, JobDescription.title,
                                     JobDescription.client_company_id).filter(JobDescription.id.in_(list(jd_ids) or ["-"])).all()}
    company_ids = {d.vendor_company_id for d in deps if d.vendor_company_id} | {j.client_company_id for j in jds.values() if j.client_company_id}
    companies = {c.id: c.name for c in db.query(Company.id, Company.name).filter(Company.id.in_(list(company_ids) or ["-"])).all()}
    cands = {c.id: c.full_name for c in db.query(Candidate.id, Candidate.full_name).filter(
        Candidate.id.in_([d.candidate_id for d in deps] or ["-"])).all()}

    def row(d: Deployment) -> dict:
        j = jds.get(d.jd_id)
        return {
            "id": d.id, "candidate": cands.get(d.candidate_id), "role": d.role,
            "client": companies.get(j.client_company_id) if j and j.client_company_id else None,
            "vendor": companies.get(d.vendor_company_id) if d.vendor_company_id else None,
            "payroll": d.payroll, "status": d.status, "origin": d.origin,
            "jd_code": j.code if j else None, "work_location": d.work_location,
            "onboarding_date": _iso(d.onboarding_date), "billing_start": _iso(d.billing_start), "billing_end": _iso(d.billing_end),
            "created_at": _iso(d.created_at), "notes": (d.notes or "")[:NOTE_MAX] or None,
            "started_in_month": bool(d.billing_start and start <= d.billing_start <= end),
            "ended_in_month": bool(d.billing_end and start <= d.billing_end <= end),
            "continues": d.status in ("pending", "active") and (d.billing_end is None or d.billing_end > end),
        }

    ck_by = defaultdict(list)
    for c in checkins:
        ck_by[c.created_by_id].append(c)
    out = {}
    for uid in uids:
        items = []
        my_ck = ck_by.get(uid, [])
        ck_deps = {c.deployment_id for c in my_ck}
        for d in deps:
            inv = []
            if d.rm_owner_id == uid:
                inv.append("RM owner")
            if d.created_by_id == uid:
                inv.append("created")
            if d.id in ck_deps:
                inv.append("check-ins")
            if inv:
                items.append({**row(d), "involvement": inv, "checkins_in_month": sum(1 for c in my_ck if c.deployment_id == d.id)})
        own = [row(d) for d in deps if own_cands.get(d.candidate_id) == uid]
        items.sort(key=lambda x: ({"active": 0, "pending": 1, "ended": 2}.get(x["status"], 3), x["candidate"] or ""))
        out[uid] = {
            "items": items,
            "own": own,
            "checkins": [{
                "deployment_id": c.deployment_id, "candidate": cands.get(by_id[c.deployment_id].candidate_id) if c.deployment_id in by_id else None,
                "date": _iso(c.checkin_date), "health": c.health, "note": (c.note or "")[:NOTE_MAX],
            } for c in my_ck],
            "counts": {
                "handled": len(items),
                "active": sum(1 for i in items if i["status"] == "active"),
                "pending": sum(1 for i in items if i["status"] == "pending"),
                "ended": sum(1 for i in items if i["status"] == "ended"),
                "started_in_month": sum(1 for i in items if i["started_in_month"]),
                "ended_in_month": sum(1 for i in items if i["ended_in_month"]),
                "checkins": len(my_ck),
            },
        }
    return out


# ── AI screener ───────────────────────────────────────────────────────────────
def _screenings(db: Session, uids: list[str], start: date, end: date, t0: datetime, t1: datetime) -> dict:
    # The AI Screener → Reports row builder: same joins, same test-account
    # exclusion, same IST created_at window — so the numbers agree with that page.
    from app.routers.screening_reports import _load_rows

    single = uids[0] if len(uids) == 1 else None
    rows = _load_rows(db, {"id": single or "-"}, from_=start, to=end, recruiter_id=single,
                      jd_id=None, client_id=None, mine=False)
    S = ScreeningSession
    practice = {r.id for r in db.query(S.id).filter(
        S.id.in_([r["id"] for r in rows] or ["-"]), S.blueprint["mode"].astext == "practice").all()}
    by = defaultdict(list)
    for r in rows:
        if r["id"] not in practice and r["recruiter_id"] in uids:
            by[r["recruiter_id"]].append(r)

    decisions = (
        db.query(S.id, S.candidate_id, S.jd_id, S.overall_score, InterviewReport.recommendation,
                 InterviewReport.reviewed_at, InterviewReport.approver_id)
        .join(InterviewReport, InterviewReport.id == S.interview_report_id)
        .filter(S.deleted_at.is_(None), InterviewReport.approver_id.in_(uids), InterviewReport.status == "approved",
                InterviewReport.reviewed_at >= t0, InterviewReport.reviewed_at < t1,
                or_(S.blueprint["mode"].astext.is_(None), S.blueprint["mode"].astext != "practice"))
        .order_by(InterviewReport.reviewed_at).all()
    )
    dec_c = {c.id: c.full_name for c in db.query(Candidate.id, Candidate.full_name).filter(
        Candidate.id.in_([d.candidate_id for d in decisions] or ["-"])).all()}
    dec_j = {j.id: j.code for j in db.query(JobDescription.id, JobDescription.code).filter(
        JobDescription.id.in_([d.jd_id for d in decisions if d.jd_id] or ["-"])).all()}
    dec_by = defaultdict(list)
    for d in decisions:
        dec_by[d.approver_id].append({
            "session_id": d.id, "candidate": dec_c.get(d.candidate_id), "jd_code": dec_j.get(d.jd_id),
            "score": d.overall_score, "decision": d.recommendation, "decided_at": _iso(d.reviewed_at),
        })

    out = {}
    for uid in uids:
        mine = by.get(uid, [])
        out[uid] = {
            "items": [{
                "id": r["id"], "candidate": r["candidate"], "jd_code": r["jd_code"], "jd_title": r["jd_title"],
                "client": r["client"], "status": r["status"], "attempt_no": r["attempt_no"],
                "invite_sent_at": _iso(r["invite_sent_at"]), "ended_at": _iso(r["ended_at"]),
                "score": r["score"], "ai_verdict": r["ai_verdict"], "decision": r["decision"],
                "decision_status": r["decision_status"], "awaiting": r["awaiting"],
                "created_at": _iso(r["created_at"]),
            } for r in sorted(mine, key=lambda r: r["created_at"])],
            "decisions": dec_by.get(uid, []),
            "counts": {
                "sent": len(mine),
                "completed": sum(1 for r in mine if r["status"] == "completed"),
                "in_flight": sum(1 for r in mine if r["status"] in ("invited", "in_progress")),
                "awaiting_decision": sum(1 for r in mine if r["awaiting"]),
                "decided": sum(1 for r in mine if r["decision"]),
                "lost": sum(1 for r in mine if r["status"] in SCREEN_LOST),
                "decisions_recorded": len(dec_by.get(uid, [])),
            },
        }
    return out


# ── added by the employee ─────────────────────────────────────────────────────
def manual_row(a: WorkReportActivity) -> dict:
    return {
        "id": a.id, "date": a.activity_date.isoformat(), "title": a.title, "description": a.description,
        "category": a.category, "project_name": a.project_name, "link_url": a.link_url,
        "attachment_name": a.attachment_name, "has_attachment": bool(a.attachment_key),
        "created_at": _iso(a.created_at), "updated_at": _iso(a.updated_at), "created_by_id": a.created_by_id,
    }


def _manual(db: Session, uids: list[str], start: date) -> dict:
    rows = (db.query(WorkReportActivity).filter(WorkReportActivity.user_id.in_(uids), WorkReportActivity.month == start,
                                                WorkReportActivity.deleted_at.is_(None))
            .order_by(WorkReportActivity.activity_date, WorkReportActivity.created_at).all())
    by = defaultdict(list)
    for a in rows:
        by[a.user_id].append(manual_row(a))
    return {uid: {"items": by.get(uid, []), "count": len(by.get(uid, []))} for uid in uids}


# ── assembly ──────────────────────────────────────────────────────────────────
def _summary(ts: dict, rq: dict, dp: dict, sc: dict) -> dict:
    """Totals across the four sections — counts of the rows listed above, nothing estimated."""
    rc, dc, scc = rq["counts"], dp["counts"], sc["counts"]
    carried = []
    for i in rq["items"]:
        if i["category"] in ("in_progress", "pending"):
            carried.append({"module": "requirements", "label": f"{i['code']} · {i['title']}", "status": i["status"]})
    for s in rq["submissions"]:
        if s["status"] in OPEN_SUBMISSION:
            carried.append({"module": "requirements", "label": f"Profile {s['candidate'] or '—'} → {s['jd_code'] or '—'}", "status": s["status"]})
    for d in dp["items"]:
        if d["continues"]:
            carried.append({"module": "deployments", "label": f"{d['candidate'] or '—'}{' @ ' + d['client'] if d['client'] else ''}", "status": d["status"]})
    for s in sc["items"]:
        if s["status"] in ("invited", "in_progress") or s["awaiting"]:
            carried.append({"module": "screenings", "label": f"{s['candidate'] or '—'} · {s['jd_code'] or '—'}",
                            "status": "awaiting decision" if s["awaiting"] else s["status"]})

    highlights = []
    for p in rq["placements"]:
        highlights.append(f"Profile selected: {p['candidate'] or '—'} on {p['jd_code'] or '—'} ({p['jd_title'] or ''})".strip())
    for i in rq["items"]:
        if i["category"] == "completed" and ("recruiter" in i["roles"] or "handler" in i["roles"]):
            highlights.append(f"Requirement filled: {i['code']} · {i['title']}")
    for d in dp["items"]:
        if d["started_in_month"]:
            highlights.append(f"Deployment started: {d['candidate'] or '—'}{' at ' + d['client'] if d['client'] else ''} from {d['billing_start']}")
    if scc["completed"]:
        highlights.append(f"{scc['completed']} AI screening interview{'s' if scc['completed'] != 1 else ''} completed")

    activities = ts["days_recorded"] + rc["submitted"] + dc["checkins"] + dc["started_in_month"] + scc["sent"] + scc["decisions_recorded"]
    completed = rc["completed"] + rc["placed"] + scc["completed"] + dc["ended_in_month"]
    pending = rc["in_progress"] + rc["pending"] + sum(rc["submissions_by_status"].get(s, 0) for s in OPEN_SUBMISSION) \
        + dc["pending"] + scc["in_flight"] + scc["awaiting_decision"]
    return {
        "total_activities": activities, "completed": completed, "pending": pending,
        "carried_forward": carried, "highlights": highlights[:12],
        "by_module": {
            "timesheets": ts["days_recorded"],
            "requirements": rc["handled"] + rc["submitted"],
            "deployments": dc["handled"] + dc["checkins"],
            "screenings": scc["sent"] + scc["decisions_recorded"],
        },
    }


def _issues(ts: dict, summary: dict, partial: bool, today: date) -> list[dict]:
    out = []
    if partial:
        out.append({"code": "partial", "severity": "info", "message": "The month is still running — figures cover the days so far."})
    if ts["tracked"] and ts["working_days"] and ts["days_recorded"] == 0:
        out.append({"code": "no_timesheet", "severity": "warning", "message": "No timesheet entries this month."})
    elif ts["missing_dates"]:
        n = len(ts["missing_dates"])
        out.append({"code": "missing_days", "severity": "warning",
                    "message": f"{n} working day{'s' if n != 1 else ''} without a daily update.", "dates": ts["missing_dates"]})
    open_weeks = [w for w in ts["weeks"] if w["status"] in ("draft", "returned", "rejected") and date.fromisoformat(w["period_end"]) < today]
    if open_weeks:
        out.append({"code": "unsubmitted_weeks", "severity": "warning",
                    "message": f"{len(open_weeks)} timesheet week{'s' if len(open_weeks) != 1 else ''} not submitted.",
                    "weeks": [w["period_start"] for w in open_weeks]})
    waiting = [w for w in ts["weeks"] if w["status"] == "submitted"]
    if waiting:
        out.append({"code": "weeks_awaiting", "severity": "info",
                    "message": f"{len(waiting)} timesheet week{'s' if len(waiting) != 1 else ''} still awaiting approval."})
    if summary["total_activities"] == 0 and not summary.get("manual_count"):
        out.append({"code": "no_activity", "severity": "warning", "message": "No recorded activity in any of the four modules."})
    return out


def _fingerprint(data: dict) -> str:
    body = {k: v for k, v in data.items() if k not in ("as_of", "fingerprint")}
    return hashlib.sha1(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def build_reports(db: Session, month: date, user_ids: Optional[list[str]] = None,
                  *, keep_all: bool = False) -> dict[str, dict]:
    """uid → report data for `month`. Without `user_ids`, everyone expected to
    work that month plus anyone with recorded activity. `keep_all` returns
    the listed users even with no activity (single-report refresh)."""
    start, end = month, month_end(month)
    today = ist_today()
    if start > today:
        raise ValueError("That month hasn't started yet")
    until = min(end, today)
    partial = today <= end
    t0, t1 = _ist(start), _ist(end + timedelta(days=1))

    users = _people(db, start, end, user_ids)
    uids = list(users)
    if not uids:
        return {}
    ts = _timesheets(db, uids, users, start, end, until)
    rq = _requirements(db, uids, t0, t1)
    dp = _deployments(db, uids, start, end, t0, t1)
    sc = _screenings(db, uids, start, end, t0, t1)
    mn = _manual(db, uids, start)

    managers = {m.id: m.name for m in db.query(User.id, User.name).filter(
        User.id.in_([u.manager_id for u in users.values() if u.manager_id] or ["-"])).all()}
    as_of = datetime.now(timezone.utc).isoformat()
    out = {}
    for uid, u in users.items():
        summary = _summary(ts[uid], rq[uid], dp[uid], sc[uid])
        # Added activities are counted on their own — module totals stay module-only.
        summary["manual_count"] = mn[uid]["count"]
        summary["by_module"]["manual"] = mn[uid]["count"]
        has_activity = summary["total_activities"] > 0 or mn[uid]["count"] or rq[uid]["counts"]["handled"] or dp[uid]["counts"]["handled"] or dp[uid]["own"]
        if not (keep_all or has_activity or _expected(u, start)):
            continue
        data = {
            "schema_version": SCHEMA_VERSION,
            "month": start.strftime("%Y-%m"),
            "period": {"from": start.isoformat(), "to": end.isoformat(), "until": until.isoformat()},
            "partial": partial,
            "employee": {
                "id": u.id, "name": u.name, "email": u.email, "employee_code": u.employee_code,
                "designation": u.designation, "department": u.department,
                "manager": managers.get(u.manager_id), "hire_date": _iso(u.hire_date), "exit_date": _iso(u.exit_date),
            },
            "timesheet": ts[uid], "requirements": rq[uid], "deployments": dp[uid], "screenings": sc[uid],
            "manual": mn[uid],
            "summary": summary,
        }
        data["issues"] = _issues(ts[uid], summary, partial, today)
        data["fingerprint"] = _fingerprint(data)
        data["as_of"] = as_of
        out[uid] = data
    return out


# ── persistence ───────────────────────────────────────────────────────────────
def log_event(db: Session, report: MonthlyWorkReport, event: str, actor_id: Optional[str],
              note: Optional[str] = None, from_status: Optional[str] = None) -> None:
    db.add(MonthlyWorkReportEvent(report_id=report.id, event=event, actor_id=actor_id, note=note,
                                  from_status=from_status, to_status=report.status))


def _apply(report: MonthlyWorkReport, data: dict, actor_id: Optional[str]) -> bool:
    """Write a snapshot onto the row; True when the content changed."""
    changed = (report.data or {}).get("fingerprint") != data["fingerprint"]
    report.data = data
    report.activity_count = data["summary"]["total_activities"]
    report.issue_count = sum(1 for i in data["issues"] if i["severity"] == "warning")
    report.partial = bool(data["partial"])
    report.generated_at = datetime.now(timezone.utc)
    report.generated_by_id = actor_id
    report.generation_count = (report.generation_count or 0) + 1
    return changed


def _lock_month(db: Session, month: date) -> None:
    # Scheduler and a manual Generate for the same month serialise here; the
    # unique (user, month) index is the backstop.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"work_reports:{month.isoformat()}"})


def generate_month(db: Session, month: date, *, actor_id: Optional[str] = None,
                   user_ids: Optional[list[str]] = None,
                   refresh: tuple[str, ...] = REFRESHABLE_STATUSES) -> dict:
    """Create missing reports for the month and rebuild those whose status is
    in `refresh`. Never touches submitted / resubmitted / approved rows.
    Returns counts and the ids of newly created reports. Commits."""
    _lock_month(db, month)
    built = build_reports(db, month, user_ids)
    existing = {r.user_id: r for r in db.query(MonthlyWorkReport).filter(
        MonthlyWorkReport.month == month, MonthlyWorkReport.user_id.in_(list(built) or ["-"])).all()}
    created, refreshed, unchanged, frozen = [], 0, 0, 0
    for uid, data in built.items():
        r = existing.get(uid)
        if r is None:
            r = MonthlyWorkReport(user_id=uid, month=month, status="generated")
            db.add(r)
            _apply(r, data, actor_id)
            db.flush()
            log_event(db, r, "generated", actor_id, note=None if actor_id else "scheduled")
            created.append(r.id)
        elif r.status in refresh:
            if _apply(r, data, actor_id):
                log_event(db, r, "refreshed", actor_id, note=None if actor_id else "scheduled", from_status=r.status)
                refreshed += 1
            else:
                unchanged += 1
        else:
            frozen += 1
    db.commit()
    log.info("work_reports month=%s actor=%s created=%d refreshed=%d unchanged=%d frozen=%d",
             month, actor_id or "scheduler", len(created), refreshed, unchanged, frozen)
    return {"month": month.strftime("%Y-%m"), "created": len(created), "refreshed": refreshed,
            "unchanged": unchanged, "frozen": frozen, "created_ids": created}


def refresh_report(db: Session, report: MonthlyWorkReport, actor_id: Optional[str], *, record: bool = True) -> bool:
    """Rebuild one report's snapshot (caller checks status + permission). Flushes, doesn't commit."""
    _lock_month(db, report.month)
    data = build_reports(db, report.month, [report.user_id], keep_all=True).get(report.user_id)
    if data is None:
        raise ValueError("This person is outside the month's employment window")
    changed = _apply(report, data, actor_id)
    if record:
        log_event(db, report, "refreshed", actor_id, note=None if changed else "no changes", from_status=report.status)
    db.flush()
    return changed


def expected_user_ids(db: Session, month: date) -> set[str]:
    """People who should have a report for the month even without activity — the
    'missing' check on the team list."""
    start, end = month, month_end(month)
    return {uid for uid, u in _people(db, start, end, None).items() if _expected(u, start)}


def run_scheduled(db: Session, today: Optional[date] = None) -> dict:
    """Daily beat entry: make sure last month's reports exist and that the ones
    nobody has touched yet reflect late timesheet edits. Tells each person once,
    when their report is first created."""
    from app.services.notifications import notify

    month = previous_month(today)
    out = generate_month(db, month, actor_id=None, refresh=("generated",))
    if out["created_ids"]:
        label = month.strftime("%B %Y")
        for r in db.query(MonthlyWorkReport).filter(MonthlyWorkReport.id.in_(out["created_ids"])).all():
            try:
                notify(db, user_ids=[r.user_id], actor_id=None, kind="work_report_ready",
                       title=f"Your {label} work report is ready",
                       body="Review what was collected from your timesheets, requirements, deployments and screenings, then submit it.",
                       entity_type="work_report", entity_id=r.id, in_app_dedupe_window_hours=24)
            except Exception:
                log.exception("work_report_ready notify failed report=%s", r.id)
        db.commit()
    return {k: v for k, v in out.items() if k != "created_ids"}
