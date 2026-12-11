"""AI Screener reports — the second page of the screener section.

Two endpoints, one filter vocabulary:

  GET /screenings/reports/summary   funnel, recruiter scorecard, role pipeline,
                                    timing — every number the page shows
  GET /screenings/reports/sessions  the record-wise register behind those
                                    numbers (one row per session), with presets
                                    (decision queue, expiring links, …), search,
                                    paging and `format=csv`

Scoping matches the screener list: anyone with interviews.view sees the whole
team (the list already shows every recruiter's rows); `mine=true` narrows to
the caller's own invites. Financials are deliberately absent — cost lives in
another app (Satish, 2026-09-15).

Everything is computed in Python over the filtered sessions: the table is a
few hundred rows a month, and one pass keeps the funnel, scorecard and
register consistent with each other (same rows, same definitions).
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import datetime, timedelta, timezone, date
from statistics import median
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy import func as safunc, or_
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.config import get_settings
from app.database import get_db
from app.models.candidate import Candidate
from app.models.company import Company
from app.models.interview import InterviewReport
from app.models.jd import JobDescription
from app.models.screening import ScreeningSession, ScreeningTurn
from app.models.user import User

router = APIRouter(prefix="/screenings/reports", tags=["AI Screener reports"])

IST = ZoneInfo("Asia/Kolkata")
LOST = ("expired", "cancelled", "abandoned", "inconclusive")
PRESETS = ("all", "queue", "unopened", "expiring", "lost", "rescreens", "flagged", "decided", "proceed")
FLAG_THRESHOLD = 70   # same line the list draws: trust < 70 = "has red flags"
EXPIRING_HOURS = 48


# ── row model ────────────────────────────────────────────────────────────────

def _excluded_user_ids(db: Session) -> list[str]:
    """People whose screenings are internal tests (SCREENER_REPORT_EXCLUDE)."""
    raw = get_settings().screener_report_exclude
    emails = [e.strip().lower() for e in raw.split(",") if e.strip()]
    if not emails:
        return []
    return [u.id for u in db.query(User.id).filter(safunc.lower(User.email).in_(emails)).all()]


def _hours(a: Optional[datetime], b: Optional[datetime]) -> Optional[float]:
    if not a or not b:
        return None
    return round((b - a).total_seconds() / 3600, 1)


def _load_rows(db: Session, current: dict, *, from_: Optional[date], to: Optional[date],
               recruiter_id: Optional[str], jd_id: Optional[str], client_id: Optional[str],
               mine: bool, on: Optional[date] = None) -> list[dict]:
    """Flat dicts, one per session, already joined to candidate / JD / client /
    recruiter / decision, with the derived facts every report needs."""
    S = ScreeningSession
    q = (
        db.query(
            S.id, S.candidate_id, S.jd_id, S.status, S.attempt_no,
            S.invite_sent_at, S.invite_opened_at, S.consent_given_at, S.invite_expires_at,
            S.scheduled_at, S.started_at, S.ended_at, S.duration_sec,
            S.overall_score, S.recommendation, S.created_by_id, S.created_at,
            S.interview_report_id, S.share_token_hash, S.outcome_reason,
            S.report["jd_fit"]["score"].astext.label("fit"),
            S.report["jd_fit"]["coverage_pct"].astext.label("coverage"),
            S.report["integrity"]["score"].astext.label("trust"),
            safunc.jsonb_array_length(S.integrity_flags).label("flag_count"),
            S.candidate_feedback["rating"].astext.label("rating"),
        )
        .filter(S.deleted_at.is_(None), S.status != "draft")
    )
    if on:
        # "Today's interviews": the slot or the actual start falls on that IST
        # day — regardless of when the invite was created.
        day0 = datetime.combine(on, datetime.min.time(), tzinfo=IST)
        day1 = day0 + timedelta(days=1)
        q = q.filter(or_(S.scheduled_at.between(day0, day1), S.started_at.between(day0, day1)))
    else:
        if from_:
            q = q.filter(S.created_at >= datetime.combine(from_, datetime.min.time(), tzinfo=IST))
        if to:
            q = q.filter(S.created_at < datetime.combine(to + timedelta(days=1), datetime.min.time(), tzinfo=IST))
    if mine:
        q = q.filter(S.created_by_id == current["id"])
    elif recruiter_id:
        q = q.filter(S.created_by_id == recruiter_id)
    excluded = _excluded_user_ids(db)
    if excluded:
        q = q.filter(or_(S.created_by_id.is_(None), ~S.created_by_id.in_(excluded)))
    if jd_id:
        q = q.filter(S.jd_id == jd_id)
    if client_id:
        q = q.filter(S.jd_id.in_(db.query(JobDescription.id).filter(JobDescription.client_company_id == client_id)))
    raw = q.order_by(S.created_at.desc()).all()
    if not raw:
        return []

    ids = [r.id for r in raw]
    cand_ids = {r.candidate_id for r in raw}
    jd_ids = {r.jd_id for r in raw if r.jd_id}
    user_ids = {r.created_by_id for r in raw if r.created_by_id}
    rep_ids = {r.interview_report_id for r in raw if r.interview_report_id}

    cands = {c.id: c for c in db.query(Candidate.id, Candidate.full_name, Candidate.primary_email)
             .filter(Candidate.id.in_(cand_ids)).all()}
    jds = {j.id: j for j in db.query(JobDescription.id, JobDescription.code, JobDescription.title,
                                     JobDescription.client_company_id, JobDescription.positions)
           .filter(JobDescription.id.in_(jd_ids)).all()} if jd_ids else {}
    client_ids = {j.client_company_id for j in jds.values() if j.client_company_id}
    clients = {c.id: c.name for c in db.query(Company.id, Company.name).filter(Company.id.in_(client_ids)).all()} if client_ids else {}
    reports = {r.id: r for r in db.query(InterviewReport.id, InterviewReport.status, InterviewReport.recommendation,
                                         InterviewReport.approver_id, InterviewReport.reviewed_at)
               .filter(InterviewReport.id.in_(rep_ids)).all()} if rep_ids else {}
    user_ids |= {r.approver_id for r in reports.values() if r.approver_id}
    users = {u.id: u.name for u in db.query(User.id, User.name).filter(User.id.in_(user_ids)).all()} if user_ids else {}
    # Questions actually asked, one grouped query for the whole page.
    questions = dict(
        db.query(ScreeningTurn.session_id, safunc.count())
        .filter(ScreeningTurn.session_id.in_(ids), ScreeningTurn.kind == "question")
        .group_by(ScreeningTurn.session_id).all()
    )
    # Attempts per (candidate, requirement) — a re-screen is any row past the first.
    now = datetime.now(timezone.utc)

    rows: list[dict] = []
    for r in raw:
        c = cands.get(r.candidate_id)
        j = jds.get(r.jd_id) if r.jd_id else None
        ir = reports.get(r.interview_report_id) if r.interview_report_id else None
        decided = bool(ir and ir.status == "approved")
        awaiting = r.status == "completed" and bool(ir) and ir.status in ("pending", "needs_revision")
        trust = float(r.trust) if r.trust not in (None, "") else None
        fit = float(r.fit) if r.fit not in (None, "") else None
        hours_left = _hours(now, r.invite_expires_at) if (r.status == "invited" and r.invite_expires_at) else None
        rows.append({
            "id": r.id,
            "candidate_id": r.candidate_id,
            "candidate": c.full_name if c else None,
            "candidate_email": c.primary_email if c else None,
            "jd_id": r.jd_id, "jd_code": j.code if j else None, "jd_title": j.title if j else None,
            "positions": j.positions if j else None,
            "client_id": j.client_company_id if j else None,
            "client": clients.get(j.client_company_id) if j and j.client_company_id else None,
            "recruiter_id": r.created_by_id, "recruiter": users.get(r.created_by_id),
            "attempt_no": r.attempt_no or 1,
            "status": r.status,
            "created_at": r.created_at,
            "invite_sent_at": r.invite_sent_at, "invite_opened_at": r.invite_opened_at,
            "consent_given_at": r.consent_given_at, "invite_expires_at": r.invite_expires_at,
            "hours_left": hours_left,
            "scheduled_at": r.scheduled_at, "started_at": r.started_at, "ended_at": r.ended_at,
            "hours_to_open": _hours(r.invite_sent_at, r.invite_opened_at),
            "hours_to_start": _hours(r.invite_sent_at, r.started_at),
            "live_min": round(r.duration_sec / 60, 1) if r.duration_sec else None,
            "questions": questions.get(r.id, 0),
            "score": r.overall_score,
            "ai_verdict": r.recommendation,
            "fit": fit,
            "coverage": float(r.coverage) if r.coverage not in (None, "") else None,
            "trust": trust,
            "flag_count": int(r.flag_count or 0),
            "flagged": trust is not None and trust < FLAG_THRESHOLD,
            "decision": ir.recommendation if decided else None,
            "decision_status": ir.status if ir else None,
            "decided_by": users.get(ir.approver_id) if decided and ir.approver_id else None,
            "decided_at": ir.reviewed_at if decided else None,
            "hours_to_decide": _hours(r.ended_at, ir.reviewed_at) if decided else None,
            "awaiting": awaiting,
            "candidate_rating": float(r.rating) if r.rating not in (None, "") else None,
            "share_active": bool(r.share_token_hash),
            "outcome_reason": r.outcome_reason,
        })
    return rows


def _preset(rows: list[dict], preset: str, now: datetime) -> list[dict]:
    if preset == "queue":
        return [r for r in rows if r["awaiting"]]
    if preset == "unopened":
        return [r for r in rows if r["status"] == "invited" and not r["invite_opened_at"]]
    if preset == "expiring":
        return [r for r in rows if r["status"] == "invited" and not r["invite_opened_at"]
                and r["hours_left"] is not None and r["hours_left"] <= EXPIRING_HOURS]
    if preset == "lost":
        return [r for r in rows if r["status"] in LOST]
    if preset == "rescreens":
        return [r for r in rows if r["attempt_no"] > 1]
    if preset == "flagged":
        return [r for r in rows if r["flagged"]]
    if preset == "decided":
        return [r for r in rows if r["decision"]]
    if preset == "proceed":
        return [r for r in rows if r["decision"] == "proceed"]
    return rows


# ── filters shared by both endpoints ─────────────────────────────────────────

def _common(from_: Optional[date] = Query(None, alias="from"), to: Optional[date] = None,
            on: Optional[date] = None,
            recruiter_id: Optional[str] = None, jd_id: Optional[str] = None,
            client_id: Optional[str] = None, mine: bool = False) -> dict:
    """`on` (one day of interview activity) wins over `from`/`to` (invite creation range)."""
    if from_ and to and to < from_:
        raise HTTPException(status_code=400, detail="`to` is before `from`")
    return dict(from_=from_, to=to, on=on, recruiter_id=recruiter_id or None, jd_id=jd_id or None,
                client_id=client_id or None, mine=mine)


# ── summary ──────────────────────────────────────────────────────────────────

def _pct(n: int, d: int) -> Optional[int]:
    return round(100 * n / d) if d else None


def _avg(vals: list[float], nd: int = 1) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), nd) if vals else None


def _med(vals: list[float]) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return round(median(vals), 1) if vals else None


def _group(rows: list[dict], key: str) -> dict:
    """Funnel + quality for one bucket of rows. Same definitions everywhere."""
    invited = [r for r in rows if r["invite_sent_at"]]
    opened = [r for r in invited if r["invite_opened_at"]]
    started = [r for r in rows if r["started_at"]]
    completed = [r for r in rows if r["status"] == "completed"]
    decided = [r for r in completed if r["decision"]]
    return {
        key: None,  # filled by caller
        "sessions": len(rows),
        "invited": len(invited), "opened": len(opened), "started": len(started),
        "completed": len(completed),
        "expired": sum(1 for r in rows if r["status"] == "expired"),
        "cancelled": sum(1 for r in rows if r["status"] == "cancelled"),
        "lost": sum(1 for r in rows if r["status"] in LOST),
        "open_pct": _pct(len(opened), len(invited)),
        "complete_pct": _pct(len(completed), len(invited)),
        "med_hours_to_open": _med([r["hours_to_open"] for r in opened]),
        "med_hours_to_start": _med([r["hours_to_start"] for r in started]),
        "avg_score": _avg([r["score"] for r in completed]),
        "avg_fit": _avg([r["fit"] for r in completed], 0),
        "avg_trust": _avg([r["trust"] for r in completed], 0),
        "flagged": sum(1 for r in completed if r["flagged"]),
        "awaiting": sum(1 for r in completed if r["awaiting"]),
        "decided": len(decided),
        "proceed": sum(1 for r in decided if r["decision"] == "proceed"),
        "hold": sum(1 for r in decided if r["decision"] == "hold"),
        "reject": sum(1 for r in decided if r["decision"] == "reject"),
        "med_hours_to_decide": _med([r["hours_to_decide"] for r in decided]),
        "rescreens": sum(1 for r in rows if r["attempt_no"] > 1),
        "avg_candidate_rating": _avg([r["candidate_rating"] for r in completed], 2),
        "ratings": sum(1 for r in completed if r["candidate_rating"] is not None),
        "avg_live_min": _avg([r["live_min"] for r in completed]),
    }


@router.get("/summary")
def summary(
    f: dict = Depends(_common),
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    rows = _load_rows(db, current, **f)
    now = datetime.now(timezone.utc)

    # Recruiter scorecard
    by_rec: dict[str, list] = defaultdict(list)
    for r in rows:
        by_rec[r["recruiter_id"] or ""].append(r)
    recruiters = []
    for rid, rs in by_rec.items():
        g = _group(rs, "recruiter_id")
        g["recruiter_id"] = rid or None
        g["recruiter"] = rs[0]["recruiter"] or "Unknown"
        g["jds"] = len({r["jd_id"] for r in rs if r["jd_id"]})
        g["candidates"] = len({r["candidate_id"] for r in rs})
        recruiters.append(g)
    # Everyone who has EVER run a screening stays on the scorecard (with zeros)
    # so a quiet week shows as a quiet week, not as a missing person (Satish
    # 2026-09-15: "other members also conduct the interviews like Sakshi,
    # Prathana"). Same list feeds the Recruiter filter options.
    excluded = set(_excluded_user_ids(db))
    ever = [
        u for u in db.query(User.id, User.name)
        .filter(User.id.in_(db.query(ScreeningSession.created_by_id)
                            .filter(ScreeningSession.deleted_at.is_(None), ScreeningSession.created_by_id.isnot(None))))
        .all() if u.id not in excluded
    ]
    ever_names = {u.id: u.name for u in ever}
    for uid, name in ever_names.items():
        if uid not in by_rec and not (f["mine"] or f["recruiter_id"]):
            g = _group([], "recruiter_id")
            g.update({"recruiter_id": uid, "recruiter": name, "jds": 0, "candidates": 0})
            recruiters.append(g)
    recruiters.sort(key=lambda g: (-g["completed"], -g["invited"], g["recruiter"]))

    # Role pipeline
    by_jd: dict[str, list] = defaultdict(list)
    for r in rows:
        by_jd[r["jd_id"] or ""].append(r)
    roles = []
    for jid, rs in by_jd.items():
        g = _group(rs, "jd_id")
        g.update({"jd_id": jid or None, "jd_code": rs[0]["jd_code"], "jd_title": rs[0]["jd_title"] or "No requirement",
                  "client_id": rs[0]["client_id"], "client": rs[0]["client"], "positions": rs[0]["positions"],
                  "recruiters": len({r["recruiter_id"] for r in rs if r["recruiter_id"]}),
                  "candidates": len({r["candidate_id"] for r in rs})})
        roles.append(g)
    roles.sort(key=lambda g: (-g["sessions"], g["jd_title"] or ""))

    # Client digest
    by_client: dict[str, list] = defaultdict(list)
    for r in rows:
        by_client[r["client_id"] or ""].append(r)
    clients = []
    for cid, rs in by_client.items():
        g = _group(rs, "client_id")
        g.update({"client_id": cid or None, "client": rs[0]["client"] or "No client",
                  "roles": len({r["jd_id"] for r in rs if r["jd_id"]}),
                  "shared": sum(1 for r in rs if r["share_active"])})
        clients.append(g)
    clients.sort(key=lambda g: -g["sessions"])

    # Timing (IST — the team's clock)
    by_hour = [0] * 24
    by_weekday = [0] * 7
    for r in rows:
        if r["started_at"]:
            local = r["started_at"].astimezone(IST)
            by_hour[local.hour] += 1
            by_weekday[local.weekday()] += 1
    scheduled = [r for r in rows if r["invite_sent_at"] and r["scheduled_at"]]
    anytime = [r for r in rows if r["invite_sent_at"] and not r["scheduled_at"]]

    total = _group(rows, "total"); total.pop("total")
    total["unopened"] = len(_preset(rows, "unopened", now))
    total["expiring"] = len(_preset(rows, "expiring", now))
    total["candidates"] = len({r["candidate_id"] for r in rows})
    total["jds"] = len({r["jd_id"] for r in rows if r["jd_id"]})
    total["recruiters"] = len({r["recruiter_id"] for r in rows if r["recruiter_id"]})

    # AI verdict vs human decision
    agreement: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        if r["decision"] and r["ai_verdict"]:
            agreement[r["ai_verdict"]][r["decision"]] += 1

    return {
        "generated_at": now,
        "total": total,
        "recruiters": recruiters,
        "roles": roles,
        "clients": clients,
        "timing": {
            "by_hour_ist": by_hour, "by_weekday": by_weekday,
            "scheduled": {"invited": len(scheduled), "completed": sum(1 for r in scheduled if r["status"] == "completed"),
                          "lost": sum(1 for r in scheduled if r["status"] in LOST)},
            "anytime": {"invited": len(anytime), "completed": sum(1 for r in anytime if r["status"] == "completed"),
                        "lost": sum(1 for r in anytime if r["status"] in LOST)},
        },
        "agreement": {k: dict(v) for k, v in agreement.items()},
        "options": {
            "recruiters": sorted([{"id": uid, "name": name} for uid, name in ever_names.items()], key=lambda x: x["name"]),
            "jds": sorted([{"id": g["jd_id"], "code": g["jd_code"], "title": g["jd_title"], "client": g["client"]} for g in roles if g["jd_id"]],
                          key=lambda x: x["title"] or ""),
            "clients": sorted([{"id": g["client_id"], "name": g["client"]} for g in clients if g["client_id"]],
                              key=lambda x: x["name"]),
        },
    }


# ── register ─────────────────────────────────────────────────────────────────

CSV_COLUMNS = [
    ("candidate", "Candidate"), ("candidate_email", "Email"), ("jd_code", "Requirement"), ("jd_title", "Role"),
    ("client", "Client"), ("recruiter", "Recruiter"), ("attempt_no", "Attempt"), ("status", "Status"),
    ("invite_sent_at", "Invite sent"), ("invite_opened_at", "Opened"), ("consent_given_at", "Consent"),
    ("scheduled_at", "Scheduled slot"), ("started_at", "Started"), ("ended_at", "Ended"),
    ("hours_to_open", "Hours to open"), ("hours_to_start", "Hours to start"), ("live_min", "Live minutes"),
    ("questions", "Questions asked"), ("score", "Score /10"), ("ai_verdict", "AI verdict"),
    ("fit", "JD fit %"), ("coverage", "Coverage %"), ("trust", "Trust /100"), ("flag_count", "Flag events"),
    ("decision", "Decision"), ("decided_by", "Decided by"), ("decided_at", "Decided at"), ("hours_to_decide", "Hours to decide"),
    ("candidate_rating", "Candidate rating"), ("share_active", "Share link"), ("invite_expires_at", "Link expires"),
    ("outcome_reason", "Outcome note"),
]

SORTABLE = {"created_at", "invite_sent_at", "started_at", "ended_at", "score", "fit", "trust", "hours_to_open",
            "hours_to_decide", "candidate", "recruiter", "jd_title", "status", "hours_left", "live_min", "questions"}


def _fmt(v):
    if isinstance(v, datetime):
        return v.astimezone(IST).strftime("%Y-%m-%d %H:%M")
    if isinstance(v, bool):
        return "yes" if v else ""
    return "" if v is None else v


@router.get("/sessions")
def sessions(
    f: dict = Depends(_common),
    preset: str = "all",
    q: Optional[str] = None,
    status: Optional[str] = None,
    sort: str = "created_at",
    desc: bool = True,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    format: Optional[str] = None,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    if preset not in PRESETS:
        raise HTTPException(status_code=400, detail=f"preset must be one of {', '.join(PRESETS)}")
    rows = _load_rows(db, current, **f)
    rows = _preset(rows, preset, datetime.now(timezone.utc))
    if status:
        rows = [r for r in rows if r["status"] == status]
    if q:
        needle = q.strip().lower()
        rows = [r for r in rows if any(
            needle in str(r[k] or "").lower() for k in ("candidate", "candidate_email", "jd_title", "jd_code", "client", "recruiter"))]
    if sort not in SORTABLE:
        sort = "created_at"
    # None sorts last regardless of direction.
    rows.sort(key=lambda r: (r[sort] is None, r[sort] if r[sort] is not None else 0), reverse=False)
    if desc:
        present = [r for r in rows if r[sort] is not None]
        missing = [r for r in rows if r[sort] is None]
        present.reverse()
        rows = present + missing

    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([label for _, label in CSV_COLUMNS])
        for r in rows[:5000]:
            w.writerow([_fmt(r[k]) for k, _ in CSV_COLUMNS])
        name = f"screener-{preset}-{datetime.now(IST).strftime('%Y%m%d-%H%M')}.csv"
        return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"'})

    total = len(rows)
    start = (page - 1) * page_size
    return {"total": total, "page": page, "page_size": page_size, "rows": rows[start:start + page_size]}
