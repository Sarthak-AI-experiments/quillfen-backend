"""Read-only recruitment reports: per-requirement, per-client, team performance.

All compute on demand from JobDescription / JDAssignment / Interview /
InterviewReport. Mirrors the style of services/reports.py.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.jd import JobDescription, JDAssignment
from app.models.interview import Interview, InterviewReport
from app.models.company import Company
from app.models.user import User
from app.auth.permissions import filter_by_scope

# Health thresholds (days) — tunable.
JD_AT_RISK_DAYS = 7
JD_BAD_DAYS = 14
# Submission SLA: a submission still sitting at "submitted" (profile not shared/
# advanced) for this long is at-risk / bad.
SUB_AT_RISK_DAYS = 1
SUB_BAD_DAYS = 3

PLACED = "placed"
ADVANCED_STATUSES = ("interviewing", "offered", "placed")  # past "submitted"


def _range(from_: Optional[datetime], to: Optional[datetime]) -> tuple[datetime, datetime]:
    end = to or datetime.now(timezone.utc)
    start = from_ or (end - timedelta(days=90))
    return start, end


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _days(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 86400.0


def jd_health(jd: JobDescription, has_placement: bool, age_days: float) -> str:
    """Good | at_risk | bad for a JD."""
    if jd.status in ("filled", "cancelled") or has_placement:
        return "good"
    if age_days > JD_BAD_DAYS:
        return "bad"
    if age_days > JD_AT_RISK_DAYS:
        return "at_risk"
    return "good"


def _scoped_jds(db: Session, user_id: str):
    q = db.query(JobDescription).filter(JobDescription.deleted_at.is_(None))
    return filter_by_scope(
        q, db=db, user_id=user_id, module="jds", action="view",
        owner_column=JobDescription.assigned_to_user_id,
    )


def _name_map(db: Session, user_ids: set[str]) -> dict[str, str]:
    if not user_ids:
        return {}
    return {u.id: u.name for u in db.query(User).filter(User.id.in_(list(user_ids))).all()}


def _client_name_map(db: Session, company_ids: set[str]) -> dict[str, str]:
    if not company_ids:
        return {}
    return {c.id: c.name for c in db.query(Company).filter(Company.id.in_(list(company_ids))).all()}


def per_requirement(db: Session, *, from_, to, user_id: str) -> list[dict]:
    """One row per JD (created in range) with funnel + health."""
    start, end = _range(from_, to)
    jds = (
        _scoped_jds(db, user_id)
        .filter(JobDescription.created_at >= start, JobDescription.created_at <= end)
        .all()
    )
    jd_ids = [j.id for j in jds]
    # Assignments grouped per (jd, status).
    sub_counts: dict[tuple[str, str], int] = {}
    placed_decided: dict[str, datetime] = {}
    oldest_open_sub: dict[str, datetime] = {}
    if jd_ids:
        rows = (
            db.query(JDAssignment.jd_id, JDAssignment.status, func.count(JDAssignment.id))
            .filter(JDAssignment.jd_id.in_(jd_ids), JDAssignment.deleted_at.is_(None))
            .group_by(JDAssignment.jd_id, JDAssignment.status)
            .all()
        )
        for jid, st, n in rows:
            sub_counts[(jid, st)] = n
        # Placement decided_at (for time-to-fill) + oldest un-advanced submission.
        for a in db.query(JDAssignment).filter(
            JDAssignment.jd_id.in_(jd_ids), JDAssignment.deleted_at.is_(None),
        ).all():
            if a.status == PLACED and a.decided_at:
                cur = placed_decided.get(a.jd_id)
                if not cur or a.decided_at < cur:
                    placed_decided[a.jd_id] = a.decided_at
            if a.status == "submitted":
                cur = oldest_open_sub.get(a.jd_id)
                if not cur or a.submitted_at < cur:
                    oldest_open_sub[a.jd_id] = a.submitted_at

    # Interview counts per jd (scheduled vs completed).
    iv_sched: dict[str, int] = {}
    iv_done: dict[str, int] = {}
    if jd_ids:
        for jid, st, n in (
            db.query(Interview.jd_id, Interview.status, func.count(Interview.id))
            .filter(Interview.jd_id.in_(jd_ids))
            .group_by(Interview.jd_id, Interview.status).all()
        ):
            if st == "completed":
                iv_done[jid] = iv_done.get(jid, 0) + n
            iv_sched[jid] = iv_sched.get(jid, 0) + n

    names = _name_map(db, {j.assigned_to_user_id for j in jds if j.assigned_to_user_id}
                       | {j.handler_user_id for j in jds if j.handler_user_id})
    clients = _client_name_map(db, {j.client_company_id for j in jds if j.client_company_id})
    now = _now()

    out = []
    for j in jds:
        placed = sub_counts.get((j.id, PLACED), 0)
        submitted = sum(n for (jid, _st), n in sub_counts.items() if jid == j.id)
        age = _days(j.created_at, now)
        ttf = _days(j.created_at, placed_decided[j.id]) if j.id in placed_decided else None
        # Submission SLA flag from the oldest un-advanced submission.
        sub_flag = "ok"
        if j.id in oldest_open_sub:
            sd = _days(oldest_open_sub[j.id], now)
            if sd > SUB_BAD_DAYS:
                sub_flag = "bad"
            elif sd > SUB_AT_RISK_DAYS:
                sub_flag = "at_risk"
        out.append({
            "jd_id": j.id, "code": j.code, "title": j.title,
            "client": clients.get(j.client_company_id),
            "department": j.department, "priority": j.priority, "status": j.status,
            "recruiter": names.get(j.assigned_to_user_id),
            "handler": names.get(j.handler_user_id),
            "age_days": round(age, 1),
            "submitted": submitted,
            "interviewing": sub_counts.get((j.id, "interviewing"), 0),
            "offered": sub_counts.get((j.id, "offered"), 0),
            "placed": placed,
            "rejected": sub_counts.get((j.id, "rejected"), 0),
            "interviews_scheduled": iv_sched.get(j.id, 0),
            "interviews_completed": iv_done.get(j.id, 0),
            "time_to_fill_days": round(ttf, 1) if ttf is not None else None,
            "health": jd_health(j, placed > 0, age),
            "submission_sla": sub_flag,
        })
    out.sort(key=lambda r: ({"bad": 0, "at_risk": 1, "good": 2}[r["health"]], -r["age_days"]))
    return out


def per_client(db: Session, *, from_, to, user_id: str) -> list[dict]:
    rows = per_requirement(db, from_=from_, to=to, user_id=user_id)
    by_client: dict[str, dict] = {}
    for r in rows:
        key = r["client"] or "— Unassigned —"
        c = by_client.setdefault(key, {
            "client": key, "requirements": 0, "open": 0, "filled": 0,
            "submitted": 0, "placed": 0, "good": 0, "bad": 0,
            "_ttf": [],
        })
        c["requirements"] += 1
        if r["status"] == "open":
            c["open"] += 1
        if r["status"] == "filled":
            c["filled"] += 1
        c["submitted"] += r["submitted"]
        c["placed"] += r["placed"]
        if r["health"] == "good":
            c["good"] += 1
        elif r["health"] == "bad":
            c["bad"] += 1
        if r["time_to_fill_days"] is not None:
            c["_ttf"].append(r["time_to_fill_days"])
    out = []
    for c in by_client.values():
        ttf = c.pop("_ttf")
        c["avg_time_to_fill_days"] = round(sum(ttf) / len(ttf), 1) if ttf else None
        c["placement_rate"] = round(c["placed"] / c["submitted"], 2) if c["submitted"] else None
        out.append(c)
    out.sort(key=lambda r: -r["requirements"])
    return out


def team_performance(db: Session, *, from_, to, user_id: str, by: str = "recruiter") -> list[dict]:
    """Per recruiter (assigned_to) or handler. Uses the JD-scoped set."""
    start, end = _range(from_, to)
    owner_col = JobDescription.handler_user_id if by == "handler" else JobDescription.assigned_to_user_id
    jds = (
        _scoped_jds(db, user_id)
        .filter(JobDescription.created_at >= start, JobDescription.created_at <= end)
        .all()
    )
    jd_ids = [j.id for j in jds]
    # Per-owner JD + placement counts.
    agg: dict[str, dict] = {}

    def row(uid):
        return agg.setdefault(uid, {
            "user_id": uid, "name": None, "jds": 0, "submissions": 0,
            "interviews": 0, "placements": 0, "reports": 0, "reports_approved": 0,
            "_turnaround": [],
        })

    jd_owner = {}
    for j in jds:
        owner = j.handler_user_id if by == "handler" else j.assigned_to_user_id
        if not owner:
            continue
        jd_owner[j.id] = owner
        row(owner)["jds"] += 1

    if jd_ids:
        for a in db.query(JDAssignment).filter(
            JDAssignment.jd_id.in_(jd_ids), JDAssignment.deleted_at.is_(None),
        ).all():
            owner = jd_owner.get(a.jd_id)
            if not owner:
                continue
            row(owner)["submissions"] += 1
            if a.status == PLACED:
                row(owner)["placements"] += 1
        for iv in db.query(Interview).filter(Interview.jd_id.in_(jd_ids)).all():
            owner = jd_owner.get(iv.jd_id)
            if owner:
                row(owner)["interviews"] += 1
        for rep in db.query(InterviewReport).filter(
            InterviewReport.jd_id.in_(jd_ids), InterviewReport.deleted_at.is_(None),
        ).all():
            owner = jd_owner.get(rep.jd_id)
            if not owner:
                continue
            row(owner)["reports"] += 1
            if rep.status == "approved":
                row(owner)["reports_approved"] += 1
            if rep.reviewed_at and rep.submitted_at:
                row(owner)["_turnaround"].append(_days(rep.submitted_at, rep.reviewed_at))

    names = _name_map(db, set(agg.keys()))
    out = []
    for uid, r in agg.items():
        ta = r.pop("_turnaround")
        r["name"] = names.get(uid, uid)
        r["avg_approval_turnaround_days"] = round(sum(ta) / len(ta), 1) if ta else None
        r["approval_rate"] = round(r["reports_approved"] / r["reports"], 2) if r["reports"] else None
        r["placement_rate"] = round(r["placements"] / r["submissions"], 2) if r["submissions"] else None
        out.append(r)
    out.sort(key=lambda r: -r["placements"])
    return out
