"""AI screener — recruiter-facing endpoints.

Create+invite in one step: the recruiter gives an email + resume (+ optional
JD); we find-or-create the candidate by email, snapshot the resume/JD onto the
session, pre-generate the interview blueprint, and mail a hashed magic link.

Permission-gated under the existing "interviews" module — an AI screen is a
screening round, not a new domain.
"""
import logging
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from typing import Optional, List

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import false, or_

from app.config import get_settings
from app.database import get_db
from app.auth.permissions import require
from app.models.candidate import Candidate
from app.models.document import Document
from app.models.jd import JobDescription
from app.models.user import User
from app.models.screening import (
    ScreeningSession, ScreeningTurn, ScreeningMedia, SCREENING_STATUSES,
)
from datetime import timedelta as _td
from app.services import s3 as s3svc
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.unsubscribe import unsubscribe_url
from app.services.resume_analyser import extract_text_from_bytes
from app.services.screening_live import ALLOWED_VOICES
from app.services.practice import is_practice
from app.services.screening import generate_blueprint
from app.services.screening_tokens import make_invite_token

log = logging.getLogger(__name__)

router = APIRouter(prefix="/screenings", tags=["AI Screener"])

_LIVE = ("draft", "invited", "in_progress")

# An in_progress session with ZERO turns that has sat idle this long is not an
# interview — it is a lobby the interviewer never joined (2026-09-07: 17 hours
# of ExpiredTokenException left a row like this per candidate, and every
# re-invite then 409'd with "a live screening already exists").
STALE_UNSTARTED_MIN = 30


def _aware(v):
    if v is None:
        return None
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def classify_blocker(sess, turns: int, now=None) -> tuple[str, str]:
    """What an existing live session for the same candidate + JD means for a
    new one. Returns (action, why). action is "supersede" — cancel it quietly,
    it never got going — or "block", with a `why` that finishes the sentence
    "<candidate> ...". Pure: the router does the queries."""
    from app.services.screening import session_is_live
    now = now or datetime.now(timezone.utc)
    if sess.status == "in_progress":
        if session_is_live(sess, now):
            return "block", "is in the interview right now"
        upd = _aware(sess.updated_at)
        if turns == 0 and (upd is None or now - upd > timedelta(minutes=STALE_UNSTARTED_MIN)):
            return "supersede", "never got past the lobby"
        n = f"{turns} answer{'s' if turns != 1 else ''}"
        return "block", f"is parked mid-interview with {n} on record — score it or cancel it first"
    if sess.status == "invited":
        return "block", "already has a pending invite for this requirement — resend that one, or cancel it first"
    return "block", "already has a draft for this requirement — open it, or cancel it first"


def _guard_live_duplicate(db: Session, cand: Candidate, jd_id: Optional[str]) -> None:
    """One live screening per candidate + JD. Supersedes never-started zombies;
    otherwise raises a 409 that names the blocker (who, status, when, by whom)
    and carries session_id so the UI can open it."""
    live = (
        db.query(ScreeningSession)
        .filter(
            ScreeningSession.candidate_id == cand.id,
            ScreeningSession.jd_id == jd_id,
            ScreeningSession.deleted_at.is_(None),
            ScreeningSession.status.in_(_LIVE),
        ).all()
    )
    now = datetime.now(timezone.utc)
    for sess in live:
        turns = db.query(ScreeningTurn).filter_by(session_id=sess.id).count()
        action, why = classify_blocker(sess, turns, now)
        if action == "supersede":
            sess.status = "cancelled"
            sess.outcome_reason = "superseded: never started — replaced by a new screening"
            sess.ended_at = now
            db.flush()
            log.info("screening %s superseded (0 turns, idle since %s)", sess.id, sess.updated_at)
            continue
        by = db.get(User, sess.created_by_id) if sess.created_by_id else None
        when = _aware(sess.invite_sent_at or sess.created_at)
        who = cand.full_name or cand.primary_email
        raise HTTPException(409, detail={
            "message": f"{who} {why}. That screening is {sess.status}, created "
                       f"{when:%d %b %H:%M} UTC by {by.name if by else 'another recruiter'}.",
            "session_id": sess.id, "status": sess.status, "candidate": who,
        })


class SessionOut(BaseModel):
    id: str
    candidate_id: str
    candidate_name: Optional[str] = None
    candidate_email: Optional[str] = None
    jd_id: Optional[str]
    jd_title: Optional[str] = None
    status: str
    attempt_no: int
    invite_sent_at: Optional[datetime]
    invite_opened_at: Optional[datetime] = None
    consent_given_at: Optional[datetime] = None
    invite_expires_at: Optional[datetime]
    scheduled_at: Optional[datetime] = None
    started_at: Optional[datetime]
    ended_at: Optional[datetime]
    duration_sec: Optional[int]
    overall_score: Optional[float]
    recommendation: Optional[str]
    summary: Optional[str]
    outcome_reason: Optional[str]
    topic_scores: Optional[list] = None
    integrity_flags: list = []
    identity_check: Optional[dict] = None
    coding: Optional[dict] = None
    report: Optional[dict] = None
    share_active: bool = False
    blueprint: Optional[dict] = None
    candidate_feedback: Optional[dict] = None
    max_duration_min: Optional[int] = None
    max_questions: Optional[int] = None
    interview_report_id: Optional[str]
    cost_usd: Optional[float]
    # Who sent the invite — the People/AI Screener adoption signal (Satish 2026-09-02).
    created_by_id: Optional[str] = None
    created_by_name: Optional[str] = None
    # Set when the caller self-started through a shareable practice link (no email).
    practice_link_id: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    # Candidate hover-card on the list (email is hover-only there, Satish 2026-09-02)
    candidate_phone: Optional[str] = None
    candidate_location: Optional[str] = None
    candidate_experience_years: Optional[int] = None
    # The HUMAN decision on the filed InterviewReport: {status, recommendation,
    # decided_by, reviewed_at}. None = no report filed (pre-report sessions).
    decision: Optional[dict] = None
    # The resume this screen was planned from — the session's own snapshot when
    # it has one, else the candidate's current CV. Lets the requirement view
    # open the resume next to the verdict instead of hunting the candidate.
    resume_document_id: Optional[str] = None
    # Every attempt for this candidate + requirement, oldest first, so the
    # drawer and report can switch between them. The list shows only the
    # latest, so "2 of 3" on the row needs attempt_total too.
    attempts: list = []
    attempt_total: int = 1

    class Config:
        from_attributes = True


class TurnOut(BaseModel):
    id: str
    seq: int
    kind: str
    topic_key: Optional[str]
    probe_depth: int
    question_text: Optional[str]
    answer_text: Optional[str]
    audio_start_sec: Optional[float]
    audio_end_sec: Optional[float]
    answer_latency_ms: Optional[int]
    score: Optional[float]
    score_rationale: Optional[str]
    flags: list = []
    suspicion: Optional[str] = None
    suspicion_reason: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


def _hydrate(db: Session, rows: List[ScreeningSession]) -> List[SessionOut]:
    cand_ids = {r.candidate_id for r in rows}
    jd_ids = {r.jd_id for r in rows if r.jd_id}
    cands = {c.id: c for c in db.query(Candidate).filter(Candidate.id.in_(cand_ids)).all()} if cand_ids else {}
    jds = {j.id: j for j in db.query(JobDescription).filter(JobDescription.id.in_(jd_ids)).all()} if jd_ids else {}
    from app.models.user import User
    by_ids = {r.created_by_id for r in rows if r.created_by_id}
    inviters = {u.id: u.name for u in db.query(User.id, User.name).filter(User.id.in_(by_ids)).all()} if by_ids else {}
    out = []
    from app.models.interview import InterviewReport
    rep_ids = {r.interview_report_id for r in rows if r.interview_report_id}
    reports = {ir.id: ir for ir in db.query(InterviewReport).filter(InterviewReport.id.in_(rep_ids)).all()} if rep_ids else {}
    approver_ids = {ir.approver_id for ir in reports.values() if ir.approver_id} - set(inviters)
    if approver_ids:
        inviters.update({u.id: u.name for u in db.query(User.id, User.name).filter(User.id.in_(approver_ids)).all()})
    # Sibling attempts in ONE query for every row on the page, bucketed by
    # (candidate, requirement). Per-row lookups would be 500 queries on the list.
    siblings: dict[tuple, list] = {}
    if rows:
        from sqlalchemy import tuple_
        keys = {(r.candidate_id, r.jd_id) for r in rows}
        sib_q = (db.query(ScreeningSession.id, ScreeningSession.candidate_id, ScreeningSession.jd_id,
                          ScreeningSession.attempt_no, ScreeningSession.status, ScreeningSession.created_at,
                          ScreeningSession.overall_score, ScreeningSession.recommendation)
                 .filter(ScreeningSession.deleted_at.is_(None)))
        with_jd = [k for k in keys if k[1]]
        without_jd = [k[0] for k in keys if not k[1]]
        from sqlalchemy import or_, and_
        conds = []
        if with_jd:
            conds.append(tuple_(ScreeningSession.candidate_id, ScreeningSession.jd_id).in_(with_jd))
        if without_jd:
            conds.append(and_(ScreeningSession.candidate_id.in_(without_jd), ScreeningSession.jd_id.is_(None)))
        for s in sib_q.filter(or_(*conds)).order_by(ScreeningSession.attempt_no, ScreeningSession.created_at).all():
            siblings.setdefault((s.candidate_id, s.jd_id), []).append({
                "id": s.id, "attempt_no": s.attempt_no, "status": s.status,
                "created_at": s.created_at.isoformat() if s.created_at else None,
                "overall_score": s.overall_score, "recommendation": s.recommendation,
            })
    for r in rows:
        o = SessionOut.model_validate(r)
        o.attempts = siblings.get((r.candidate_id, r.jd_id), [])
        o.attempt_total = max(len(o.attempts), 1)
        o.share_active = bool(r.share_token_hash)
        o.created_by_name = inviters.get(r.created_by_id) if r.created_by_id else None
        ir = reports.get(r.interview_report_id) if r.interview_report_id else None
        if ir is not None:
            cf = ir.custom_fields or {}
            o.decision = {
                "status": ir.status,
                "recommendation": ir.recommendation if ir.status == "approved" else None,
                "decided_by": inviters.get(ir.approver_id) if ir.approver_id else None,
                "reviewed_at": ir.reviewed_at.isoformat() if ir.reviewed_at else None,
                "note": ir.approver_feedback,
                # hold bookkeeping — shown in the drawer header and when the
                # report comes back to the queue on the revisit date
                "hold_reason": cf.get("hold_reason"),
                "revisit_at": cf.get("revisit_at"),
                "revisit_due": ir.status == "needs_revision" and bool(cf.get("revisited")),
                "previous_recommendation": ir.recommendation if ir.status == "needs_revision" else None,
            }
        c = cands.get(r.candidate_id)
        if c:
            o.candidate_name, o.candidate_email = c.full_name, c.primary_email
            o.candidate_phone = c.primary_phone
            o.candidate_location = c.location
            o.candidate_experience_years = c.years_of_experience
        o.resume_document_id = r.resume_document_id or (c.resume_document_id if c else None)
        j = jds.get(r.jd_id) if r.jd_id else None
        if j:
            o.jd_title = j.title
        out.append(o)
    return out


def _mode_filter(mode: Optional[str]):
    """Practice calls and screenings share a table but never a list: the
    screener shows sessions without a mode, /admin/practice shows mode=practice."""
    m = ScreeningSession.blueprint["mode"].astext
    if mode == "practice":
        return m == "practice"
    return or_(m.is_(None), m != "practice")


@router.get("", response_model=List[SessionOut])
def list_sessions(
    status: Optional[str] = None,
    jd_id: Optional[str] = None,
    candidate_id: Optional[str] = None,
    all_attempts: bool = False,
    mode: Optional[str] = None,     # "practice" = pitch-practice calls only; absent = screenings only
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    """One row per candidate + requirement by default — the LATEST attempt.
    Earlier attempts are reachable from that row (drawer / report switcher),
    not as their own lines; `all_attempts=true` restores every row."""
    q = db.query(ScreeningSession).filter(ScreeningSession.deleted_at.is_(None), _mode_filter(mode))
    if status:
        q = q.filter(ScreeningSession.status == status)
    # An explicitly-sent-but-blank filter must match NOTHING, not everything:
    # `?jd_id=` from a caller whose id was undefined used to silently drop the
    # filter and return every screening in the org. Absent (None) still means
    # "no filter"; present-and-empty means "no such requirement".
    if jd_id is not None:
        q = q.filter(ScreeningSession.jd_id == jd_id) if jd_id else q.filter(false())
    if candidate_id is not None:
        q = q.filter(ScreeningSession.candidate_id == candidate_id) if candidate_id else q.filter(false())
    rows = q.order_by(ScreeningSession.created_at.desc()).limit(500).all()
    if not all_attempts and not status:
        rows = latest_attempts(rows)
    return _hydrate(db, rows)


def latest_attempts(rows: List[ScreeningSession]) -> List[ScreeningSession]:
    """Keep one session per (candidate, requirement): the highest attempt_no,
    ties broken by newest. Pure, order-preserving over the survivors."""
    best: dict[tuple, ScreeningSession] = {}
    for r in rows:
        k = (r.candidate_id, r.jd_id)
        cur = best.get(k)
        if cur is None or (r.attempt_no or 0, r.created_at) > (cur.attempt_no or 0, cur.created_at):
            best[k] = r
    keep = {id(r) for r in best.values()}
    return [r for r in rows if id(r) in keep]


class PreviewInviteIn(BaseModel):
    full_name: Optional[str] = None
    jd_id: Optional[str] = None
    max_duration_min: Optional[int] = None
    scheduled_at: Optional[datetime] = None


@router.post("/preview-invite")
def preview_invite(
    body: PreviewInviteIn,
    current: dict = Depends(require("interviews", "create")),
    db: Session = Depends(get_db),
):
    """The invite email exactly as the candidate would receive it, rendered
    from the form's current values. Nothing is stored or sent."""
    settings = get_settings()
    role_title = None
    if body.jd_id:
        jd = db.get(JobDescription, body.jd_id)
        role_title = jd.title if jd else None
    minutes = max(5, min(120, body.max_duration_min or settings.screener_max_duration_min))
    first = (body.full_name or "").strip().split(" ")[0] or None
    subject, html, _text = _invite_email_content(
        role_title=role_title, first_name=first, minutes=minutes, scheduled_at=body.scheduled_at,
        link=f"{settings.frontend_url}/screen?token=preview", ttl_days=settings.screener_invite_ttl_days,
        unsubscribe=None,
    )
    fn, _rt = _inviter_sender(db, ScreeningSession(created_by_id=current["id"]))
    return {"subject": subject, "html": html, "from_name": fn,
            "expires_in_days": settings.screener_invite_ttl_days}


@router.get("/existing")
def existing_for_candidate(
    email: Optional[str] = None,
    candidate_id: Optional[str] = None,
    jd_id: Optional[str] = None,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    """Has this candidate been screened (for this requirement) before? Answers
    the invite form as soon as email + JD are typed, so the recruiter sees
    'already invited on 11 Sep by Nikita · waiting' BEFORE pressing Send —
    the 409 after the fact was the complaint (Satish 2026-09-16)."""
    cand_ids: list[str] = []
    if candidate_id:
        cand_ids = [candidate_id]
    elif email and "@" in email:
        cand_ids = [c.id for c in db.query(Candidate.id)
                    .filter(Candidate.primary_email == email.strip().lower(), Candidate.deleted_at.is_(None)).all()]
    if not cand_ids:
        return {"session": None}
    q = db.query(ScreeningSession).filter(ScreeningSession.candidate_id.in_(cand_ids), ScreeningSession.deleted_at.is_(None))
    if jd_id:
        q = q.filter(ScreeningSession.jd_id == jd_id)
    sess = q.order_by(ScreeningSession.created_at.desc()).first()
    if not sess:
        return {"session": None}
    by = db.get(User, sess.created_by_id) if sess.created_by_id else None
    jd = db.get(JobDescription, sess.jd_id) if sess.jd_id else None
    return {"session": {
        "id": sess.id, "status": sess.status, "attempt_no": sess.attempt_no or 1,
        "live": sess.status in _LIVE, "same_jd": bool(jd_id) and sess.jd_id == jd_id,
        "created_at": sess.created_at, "invite_expires_at": sess.invite_expires_at,
        "created_by_name": by.name if by else None, "jd_title": jd.title if jd else None,
        "overall_score": sess.overall_score, "recommendation": sess.recommendation,
    }}


@router.get("/stats/summary")
def stats_summary(
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    """Funnel + quality numbers for the screener dashboard strip."""
    from sqlalchemy import func as safunc
    rows = (
        db.query(ScreeningSession.status, safunc.count(), safunc.avg(ScreeningSession.overall_score))
        .filter(ScreeningSession.deleted_at.is_(None), _mode_filter(None))
        .group_by(ScreeningSession.status).all()
    )
    by_status = {st: {"count": c, "avg_score": float(a) if a is not None else None} for st, c, a in rows}
    recs = (
        db.query(ScreeningSession.recommendation, safunc.count())
        .filter(ScreeningSession.deleted_at.is_(None), _mode_filter(None),
                ScreeningSession.recommendation.isnot(None))
        .group_by(ScreeningSession.recommendation).all()
    )
    total_cost = (
        db.query(safunc.sum(ScreeningSession.cost_usd))
        .filter(ScreeningSession.deleted_at.is_(None), _mode_filter(None)).scalar()
    )
    from sqlalchemy import cast, Float, func as _f
    rating_avg = (
        db.query(_f.avg(cast(ScreeningSession.candidate_feedback["rating"].astext, Float)))
        .filter(ScreeningSession.deleted_at.is_(None), _mode_filter(None),
                ScreeningSession.candidate_feedback.isnot(None)).scalar()
    )
    return {
        "by_status": by_status,
        "by_recommendation": {r: c for r, c in recs},
        "total": sum(v["count"] for v in by_status.values()),
        "total_cost_usd": float(total_cost) if total_cost else 0.0,
        "candidate_rating_avg": round(float(rating_avg), 2) if rating_avg else None,
    }


@router.get("/voice-health")
async def voice_health(
    current: dict = Depends(require("interviews", "view", min_scope="all")),
):
    """One-click prod diagnostic: attempts a REAL Nova Sonic bidirectional
    stream open and reports the exact failure. Admin-only; costs ~nothing."""
    import asyncio
    import platform
    import sys
    import traceback
    import app.services.screening_live as sl
    from app.config import get_settings

    settings = get_settings()
    out: dict = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "sdk_importable": sl.VOICE_AVAILABLE,
        "sdk_import_error": getattr(sl, "_VOICE_IMPORT_ERROR", None),
        "bedrock_region": settings.bedrock_region,
        "sonic_model": sl.SONIC_MODEL_ID,
    }
    try:
        from smithy_http.aio.crt import AWSCRTHTTPClient  # noqa: F401
        out["crt_transport"] = "ok"
    except Exception as e:
        out["crt_transport"] = f"MISSING: {e}"
    try:
        import boto3
        creds = boto3.Session().get_credentials()
        out["aws_credentials"] = (
            f"present (method: {getattr(creds, 'method', 'unknown')})" if creds else "MISSING"
        )
    except Exception as e:
        out["aws_credentials"] = f"error: {e}"

    if not sl.VOICE_AVAILABLE or "MISSING" in str(out.get("crt_transport")):
        out["sonic"] = "skipped — prerequisites missing"
        out["ok"] = False
        return out

    session = sl.SonicSession(system_prompt="Health check. Say nothing.",
                              on_user_text=lambda t: None, on_assistant_text=lambda t: None)
    try:
        await asyncio.wait_for(session.start(), timeout=20)
        out["sonic"] = "ok — bidirectional stream opened"
        out["ok"] = True
    except Exception as e:
        tb = traceback.format_exc().strip().splitlines()
        out["sonic"] = f"FAILED: {type(e).__name__}: {str(e)[:400]}"
        out["sonic_trace_tail"] = tb[-3:]
        out["ok"] = False
    finally:
        try:
            await session.close()
        except Exception:
            pass
    return out


@router.post("/{session_id}/share")
def create_share_link(
    session_id: str,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    """Mint (or re-mint) a view-only report link — no login needed to open it.
    Re-minting rotates the token, killing any previously shared link."""
    from app.config import get_settings
    from app.services.screening_tokens import make_share_token
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    if sess.status not in ("completed", "inconclusive", "abandoned"):
        raise HTTPException(400, "Reports can be shared once the interview has finished")
    token, token_hash = make_share_token(session_id)
    sess.share_token_hash = token_hash
    db.commit()
    return {"url": f"{get_settings().frontend_url}/report?token={token}", "expires_days": 30}


@router.post("/{session_id}/share/revoke")
def revoke_share_link(
    session_id: str,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    sess.share_token_hash = None
    db.commit()
    return {"ok": True}


@router.post("/{session_id}/rescore")
def rescore_session(
    session_id: str,
    current: dict = Depends(require("interviews", "edit")),
    db: Session = Depends(get_db),
):
    """Re-run the scoring pass on a finished session — regenerates the v2
    report document (competencies, probes, analytics) for sessions scored by
    an older engine. Does not touch the transcript or filed InterviewReport."""
    from app.services.screening import finalize_session
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    if sess.status not in ("completed", "inconclusive", "abandoned"):
        raise HTTPException(400, f"Cannot rescore a session in status {sess.status}")
    prior_report_id = sess.interview_report_id
    prior_status = sess.status
    sess.status = "in_progress"          # finalize's happy path requires it
    finalize_session(db, sess)
    if sess.status == "completed" and prior_report_id:
        # keep the original filed report; drop the duplicate finalize created
        if sess.interview_report_id and sess.interview_report_id != prior_report_id:
            from app.models.interview import InterviewReport, InterviewReportStep
            dup = db.get(InterviewReport, sess.interview_report_id)
            if dup is not None:
                db.query(InterviewReportStep).filter_by(report_id=dup.id).delete()
                db.delete(dup)
            sess.interview_report_id = prior_report_id
    if sess.status == "in_progress":
        sess.status = prior_status
    db.commit()
    db.refresh(sess)
    return _hydrate(db, [sess])[0]


@router.get("/{session_id}/export.json")
def export_report_json(
    session_id: str,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    """Machine-readable report for ATS/BI integrations — the same versioned
    document the UI renders, plus transcript and identifiers."""
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    cand = db.get(Candidate, sess.candidate_id)
    turns = (db.query(ScreeningTurn).filter_by(session_id=session_id)
             .order_by(ScreeningTurn.seq).all())
    return {
        "session_id": sess.id,
        "candidate": {"id": sess.candidate_id,
                      "name": cand.full_name if cand else None,
                      "email": cand.primary_email if cand else None},
        "jd_id": sess.jd_id,
        "status": sess.status,
        "started_at": sess.started_at,
        "ended_at": sess.ended_at,
        "duration_sec": sess.duration_sec,
        "overall_score": sess.overall_score,
        "recommendation": sess.recommendation,
        "summary": sess.summary,
        "topic_scores": sess.topic_scores,
        "report": sess.report,
        "identity_check": sess.identity_check,
        "integrity_flags": sess.integrity_flags,
        "proctor": sess.proctor,
        "coding": sess.coding,
        "transcript": [
            {"seq": t.seq, "kind": t.kind, "topic": t.topic_key,
             "question": t.question_text, "answer": t.answer_text,
             "score": t.score, "suspicion": t.suspicion}
            for t in turns
        ],
    }


@router.get("/{session_id}/report.pdf")
def download_report(
    session_id: str,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    """Branded PDF evidence pack: score, rubric, identity photos, integrity
    snapshots, timeline, transcript, coding exercise."""
    from fastapi.responses import Response
    from app.services.screening_report import render_report_pdf
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    cand = db.get(Candidate, sess.candidate_id)
    pdf = render_report_pdf(db, sess)
    name = (cand.full_name if cand else "candidate").replace(" ", "-").lower()
    return Response(
        content=pdf, media_type="application/pdf",
        headers={"Content-Disposition":
                 f'attachment; filename="screening-{name}-{sess.id[:8]}.pdf"'},
    )


@router.get("/{session_id}", response_model=SessionOut)
def get_session(
    session_id: str,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    return _hydrate(db, [sess])[0]


@router.get("/{session_id}/turns", response_model=List[TurnOut])
def get_turns(
    session_id: str,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    return (
        db.query(ScreeningTurn)
        .filter(ScreeningTurn.session_id == session_id)
        .order_by(ScreeningTurn.seq).all()
    )


@router.get("/{session_id}/media")
def get_media(
    session_id: str,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    """Presigned playback URLs for the recording chunks, in order."""
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    chunks = (
        db.query(ScreeningMedia)
        .filter(ScreeningMedia.session_id == session_id,
                ScreeningMedia.deleted_at.is_(None))
        .order_by(ScreeningMedia.kind, ScreeningMedia.chunk_seq).all()
    )
    return [
        {
            "id": m.id, "kind": m.kind, "chunk_seq": m.chunk_seq,
            "offset_sec": m.offset_sec, "duration_sec": m.duration_sec,
            "url": s3svc.presign_get_asset(m.s3_key, expires=3600),
        }
        for m in chunks
    ]


class _BytesUpload:
    """A stored document wearing the UploadFile interface the invite expects."""
    def __init__(self, filename: str, data: bytes):
        self.filename = filename
        self.content_type = "application/octet-stream"
        self._data = data

    async def read(self) -> bytes:
        return self._data


@router.post("", response_model=SessionOut, status_code=201)
async def create_and_invite(
    email: Optional[str] = Form(None),
    resume: Optional[UploadFile] = File(None),
    photo: Optional[UploadFile] = File(None),
    jd_id: Optional[str] = Form(None),
    full_name: Optional[str] = Form(None),
    phone: Optional[str] = Form(None),          # kept on the candidate; invites still go by email
    scheduled_at: Optional[datetime] = Form(None),
    max_duration_min: Optional[int] = Form(None),
    max_questions: Optional[int] = Form(None),
    review: bool = Form(False),
    coding: bool = Form(False),                 # include the coding round (off by default)
    voice: Optional[str] = Form(None),          # matthew | tiffany | amy
    language: Optional[str] = Form(None),       # interview language
    accommodations: bool = Form(False),         # recruiter-approved text mode
    mode: Optional[str] = Form(None),           # None = screening | "practice" = pitch practice (role-play)
    # Internal door: a roster resource — email comes from their profile and
    # the resume defaults to the CV on file, so screening a bench person is
    # two clicks. The screener doubles as an AI mock for internal resources.
    candidate_id: Optional[str] = Form(None),
    current: dict = Depends(require("interviews", "create")),
    db: Session = Depends(get_db),
):
    """Email + resume in -> parsed, matched, blueprinted, invited.
    Or candidate_id in (roster resource) -> same pipeline off the stored CV."""
    if candidate_id:
        rc = db.query(Candidate).filter(
            Candidate.id == candidate_id, Candidate.deleted_at.is_(None)).first()
        if not rc:
            raise HTTPException(404, "Resource not found")
        email = (email or rc.primary_email or "").strip().lower()
        if "@" not in email:
            raise HTTPException(400, "This resource has no email on their profile — add one first (People page)")
        full_name = full_name or rc.full_name
        if resume is None and rc.resume_document_id:
            doc = db.query(Document).filter(
                Document.id == rc.resume_document_id, Document.deleted_at.is_(None)).first()
            if doc:
                raw_stored = s3svc.get_object_bytes(doc.s3_key)
                resume = _BytesUpload(doc.filename or "resume.pdf", raw_stored)
    else:
        email = (email or "").strip().lower()
        if "@" not in email:
            raise HTTPException(400, "Invalid email")
    # The resume is optional: without one the interview is planned from the JD
    # alone, so there has to BE a JD.
    if resume is None and not jd_id:
        raise HTTPException(400, "Pick a job description or upload a resume — the interview needs one of them to plan from")

    # cheap checks before the expensive parse: duplicate live session?
    pre_cand = (
        db.query(Candidate)
        .filter(Candidate.primary_email == email, Candidate.deleted_at.is_(None))
        .first()
    )
    if pre_cand:
        _guard_live_duplicate(db, pre_cand, jd_id)

    raw = b""
    resume_text = ""
    if resume is not None:
        raw = await resume.read()
        if len(raw) > 10 * 1024 * 1024:
            raise HTTPException(400, "Resume larger than 10 MB")
        try:
            resume_text = extract_text_from_bytes(raw, resume.filename or "resume.pdf")
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception:
            # pypdf/python-docx raise their own error types on corrupt files;
            # a bad upload is a 400, never a 500.
            log.warning("unreadable resume upload: %s", resume.filename)
            raise HTTPException(400, "Could not read that file — upload a valid PDF or DOCX")
        if not (resume_text or "").strip():
            raise HTTPException(400, "Could not extract any text from the resume. Is it scanned?")

    jd = None
    if jd_id:
        jd = db.get(JobDescription, jd_id)
        if not jd or jd.deleted_at:
            raise HTTPException(404, "JD not found")

    # find-or-create candidate by email
    cand = (
        db.query(Candidate)
        .filter(Candidate.primary_email == email, Candidate.deleted_at.is_(None))
        .first()
    )
    if not cand:
        cand = Candidate(
            full_name=full_name or email.split("@")[0].replace(".", " ").title(),
            primary_email=email,
            primary_phone=(phone or "").strip() or None,
            source="ai_screener",
            created_by=current["id"],
        )
        db.add(cand)
        db.flush()
    elif phone and phone.strip() and not cand.primary_phone:
        cand.primary_phone = phone.strip()   # fill a blank, never overwrite a known number

    _guard_live_duplicate(db, cand, jd.id if jd else None)

    prior = (
        db.query(ScreeningSession)
        .filter(ScreeningSession.candidate_id == cand.id,
                ScreeningSession.jd_id == (jd.id if jd else None)).count()
    )

    settings = get_settings()
    sess = ScreeningSession(
        candidate_id=cand.id,
        jd_id=jd.id if jd else None,
        status="draft",
        attempt_no=prior + 1,
        resume_text=(resume_text[:50000] or None),
        jd_snapshot=(
            {
                "title": jd.title, "description": jd.description,
                "required_skills": jd.required_skills,
                "nice_to_have_skills": jd.nice_to_have_skills,
                "seniority": jd.seniority,
                "years_min": jd.years_of_experience_min,
                "years_max": jd.years_of_experience_max,
            } if jd else None
        ),
        # The time cap is the ONLY hard stop (default 45 min). max_questions is
        # a planning target that sizes the bank — it never ends an interview.
        max_duration_min=max(5, min(120, max_duration_min)) if max_duration_min
            else (max(5, min(120, int(jd.interview_plan["duration_min"])))
                  if jd is not None and isinstance(jd.interview_plan, dict) and jd.interview_plan.get("duration_min")
                  else settings.screener_max_duration_min),
        max_questions=max(3, min(30, max_questions or settings.screener_max_questions)),
        scheduled_at=scheduled_at,
        created_by_id=current["id"],
    )
    db.add(sess)
    db.flush()

    # store the resume file alongside other candidate docs
    if resume is not None and raw:
        s3_key = s3svc.make_key("screenings", sess.id, resume.filename or "resume.pdf")
        try:
            s3svc.put_object_bytes(s3_key, raw, resume.content_type or "application/octet-stream")
        except Exception:
            log.exception("resume upload to s3 failed for screening %s", sess.id)

    # optional reference photo — enables the lobby identity check
    if photo is not None:
        praw = await photo.read()
        if len(praw) > 5 * 1024 * 1024:
            raise HTTPException(400, "Photo larger than 5 MB")
        ref_key = f"screenings/{sess.id}/reference.jpg"
        try:
            s3svc.put_object_bytes(ref_key, praw, photo.content_type or "image/jpeg")
            db.add(ScreeningMedia(
                session_id=sess.id, kind="reference", chunk_seq=0, s3_key=ref_key,
                content_type=photo.content_type or "image/jpeg", size_bytes=len(praw),
                expires_at=datetime.now(timezone.utc)
                            + _td(days=settings.screener_media_retention_days),
            ))
        except Exception:
            log.exception("reference photo upload failed for screening %s", sess.id)

    # blueprint now, so the interview opens instantly for the candidate
    try:
        # Language goes INTO planning (the bank is authored in it) — it used to
        # be stamped on the blueprint only after generation, so a Hindi
        # interview got an English bank the interviewer translated live.
        generate_blueprint(db, sess, language=(language or "").strip() or None,
                           mode="practice" if mode == "practice" else None)
        bp = dict(sess.blueprint or {})
        # Challenges are always generated so the round can be switched on later
        # in draft without another LLM call; this flag is what gates them.
        bp["coding_enabled"] = bool(coding)
        if voice in ALLOWED_VOICES:
            bp["voice"] = voice
        if language:
            bp["language"] = language.strip()[:40]
        if accommodations:
            bp["accommodations"] = True
        sess.blueprint = bp
    except Exception:
        log.exception("blueprint generation failed for screening %s", sess.id)
        raise HTTPException(502, "AI blueprint generation failed — try again")

    if review:
        # Recruiter approves/edits the questions first: stay draft, no email.
        # POST /screenings/{id}/send fires the invite after approval.
        db.commit()
        db.refresh(sess)
        return _hydrate(db, [sess])[0]

    _send_invite_email(db, sess, cand, jd.title if jd else None, settings)
    db.commit()
    db.refresh(sess)
    return _hydrate(db, [sess])[0]


def _inviter_sender(db: Session, sess: ScreeningSession) -> tuple[Optional[str], Optional[str]]:
    """(from_name, reply_to) for candidate-facing mail: the recruiter who invited,
    as an outsider would recognise them — 'Jane Doe · Acme Software'."""
    if not sess.created_by_id:
        return None, None
    u = db.query(User.name, User.email).filter(User.id == sess.created_by_id).first()
    if not u or not u.name:
        return None, None
    return f"{u.name} · Acme Software", u.email


def format_slot_ist(dt: datetime) -> str:
    """The candidate's slot in IST — the recruiter picked it in IST and the
    candidate reads it in IST; a UTC time in the mail (2026-09-22: "07:30 UTC"
    for a 13:00 slot) is a missed interview. Naive datetimes are UTC (that is
    how scheduled_at is stored)."""
    from zoneinfo import ZoneInfo
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(ZoneInfo("Asia/Kolkata"))
    return f"{local:%A, %-d %B %Y} at {local:%-I:%M %p} IST"


def _invite_email_content(*, role_title: Optional[str], first_name: Optional[str], minutes: int,
                          scheduled_at: Optional[datetime], link: str, ttl_days: int,
                          unsubscribe: Optional[str], resend: bool = False,
                          practice: bool = False) -> tuple[str, str, str]:
    """(subject, html, text) of the candidate invite. Pure, so the recruiter can
    PREVIEW exactly what the candidate will get before sending (Satish
    2026-09-16) and the send path can't drift from the preview."""
    role = role_title or "a role at Acme Software"
    details = [("Practice call" if practice else "Role", role), ("Takes about", f"{minutes} minutes")]
    if scheduled_at:
        details.append(("Your slot", format_slot_ist(scheduled_at)))
    what = "call" if practice else "interview"
    # The same checklist the lobby enforces. A phone mic that the browser
    # captures as silence (LEJC, 2026-11-16) is what this is for: the caller
    # must see the mic check pass before they join.
    checklist = "\n".join([
        f"<strong>Before you join</strong>",
        f"• Join from a <strong>laptop or desktop</strong> in <strong>Google Chrome</strong> — not a phone or tablet.",
        "• When the browser asks, <strong>allow the camera and microphone</strong>.",
        "• Sit in a quiet room. Earphones with a mic work best; a laptop mic is fine.",
        "• In the check-in room, say a few words and wait until <strong>Microphone shows “Working”</strong> before you press Join.",
        f"• Keep about {minutes} minutes free, a stable internet connection, and stay on the tab until the {what} ends.",
    ])
    html, text = render_notification(
        audience="candidate",
        heading="Your practice call" if practice else "Your screening interview",
        recipient_name=first_name,
        lead=(
            f"You've been invited to a practice call for {role}. The AI plays the person "
            "you'll be calling — speak exactly as you would on a real call. They pick up "
            "first; then it's your call.\n\n"
            "It's recorded so your coach can go through it with you afterwards. Nothing "
            "here is a test of you as a person — it's practice.\n\n"
            if practice else
            f"You've been invited to a short AI-assisted screening interview for {role}. "
            "It's a voice conversation — you'll need a quiet spot, a mic and a camera.\n\n"
            "It's recorded and reviewed by a human recruiter; the AI never makes the "
            "final decision.\n\n"
        ) + checklist,
        details=details,
        preheader=f"{role} · about {minutes} minutes",
        cta_url=link,
        cta_label="Join the practice call" if practice else "Join your interview",
        note=f"The link works for {ttl_days} days and can be used once.",
        note_label="Good to know",
        unsubscribe_url=unsubscribe,
    )
    subject = (f"Your practice call: {role}" if practice else f"Your screening interview for {role}") + (" (resent)" if resend else "")
    return subject, html, text


def _send_invite_email(db: Session, sess: ScreeningSession, cand: Candidate,
                       role_title: Optional[str], settings, *, resend: bool = False) -> None:
    """First send mints the link. A RESEND is the same email with the SAME link
    — nothing on the session changes and the calendar isn't touched — unless
    the link has expired, in which case a fresh one is minted."""
    email = cand.primary_email
    scheduled_at = sess.scheduled_at
    exp = sess.invite_expires_at
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    same_link = False
    if resend and exp and exp > datetime.now(timezone.utc):
        token, token_hash = make_invite_token(sess.id, exp=exp)
        same_link = token_hash == sess.invite_token_hash
    if not same_link:
        token, token_hash = make_invite_token(sess.id)
        sess.invite_token_hash = token_hash
        sess.invite_sent_at = datetime.now(timezone.utc)
        sess.invite_expires_at = sess.invite_sent_at + timedelta(days=settings.screener_invite_ttl_days)
        sess.status = "invited"

    link = f"{settings.frontend_url}/screen?token={token}"
    subject, html, text = _invite_email_content(
        role_title=role_title, first_name=(cand.full_name or "").strip().split(" ")[0] or None,
        minutes=sess.max_duration_min or settings.screener_max_duration_min,
        scheduled_at=scheduled_at, link=link, ttl_days=settings.screener_invite_ttl_days,
        unsubscribe=unsubscribe_url(email), resend=resend, practice=is_practice(sess),
    )
    _fn, _rt = _inviter_sender(db, sess)
    queue_email(
        db, kind="ai_screen_invite", to_email=email,
        subject=subject, from_name=_fn, reply_to=_rt,
        html=html, text=text, audience="candidate",
        entity_type="screening", entity_id=sess.id,
        dedupe_key=f"ai-screen-invite:{sess.id}:{datetime.now(timezone.utc).isoformat()}",
    )
    if not same_link:
        _push_screening_event(db, sess, cand, role_title or "a role at Acme Software", link)


def _push_screening_event(db: Session, sess: ScreeningSession, cand: Candidate,
                          role: str, join_link: str) -> None:
    """Scheduled slot → real Google Calendar invite on the recruiter's
    calendar with the candidate as attendee. No Meet link — the interview
    happens through the magic link, which lives in the event description.
    Best-effort: no connected calendar never blocks the invite."""
    if not sess.scheduled_at or not sess.created_by_id:
        return
    from app.services.calendar import create_event, update_event
    duration = sess.max_duration_min or get_settings().screener_max_duration_min
    description = (
        f"AI screening interview for {role}.\n\n"
        f"Join here (this personal link is the interview room):\n{join_link}\n\n"
        "You'll need a quiet spot, a working microphone and a camera. "
        "The room opens 10 minutes before the slot."
    )
    try:
        if sess.gcal_event_id:
            # resend = same slot, fresh link — patch the description in place
            update_event(db, sess.created_by_id, sess.gcal_event_id,
                         description=description)
            return
        out = create_event(
            db, sess.created_by_id,
            summary=f"AI screening interview — {cand.full_name or 'candidate'} ({role})",
            description=description,
            start=sess.scheduled_at,
            end=sess.scheduled_at + timedelta(minutes=duration),
            attendee_emails=[cand.primary_email],
            request_meet=False,
            request_id=f"screen-{sess.id}",
        )
        if out:
            sess.gcal_event_id = out["event_id"]
            db.commit()
    except Exception:  # noqa: BLE001
        log.warning("screening calendar invite failed for %s", sess.id, exc_info=True)


class BlueprintTopicIn(BaseModel):
    key: str
    label: str
    opening_question: str
    source: Optional[str] = None      # "recruiter" -> must-ask, near-verbatim
    why: Optional[str] = None
    harder_followup: Optional[str] = None
    question_bank: Optional[list[str]] = None   # the full bank — editable
    covers: Optional[list[str]] = None


# Plan + details stay editable until the candidate actually joins: a draft
# (not yet sent) or an invited session (link out, interview not started).
_EDITABLE = ("draft", "invited")


class BlueprintPatch(BaseModel):
    topics: list[BlueprintTopicIn]
    coding_challenges: Optional[list[dict]] = None


@router.patch("/{session_id}/blueprint", response_model=SessionOut)
def edit_blueprint(
    session_id: str,
    body: BlueprintPatch,
    current: dict = Depends(require("interviews", "create")),
    db: Session = Depends(get_db),
):
    """Recruiter edits the plan any time before the candidate joins: edit or
    remove AI topics and bank questions, add must-ask questions of their own,
    adjust the coding set. The live prompt is built at connect time, so an
    invited candidate sees the edited plan when they start."""
    from sqlalchemy.orm.attributes import flag_modified
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    if sess.status not in _EDITABLE:
        raise HTTPException(400, "The plan can only be edited before the interview starts")
    if not body.topics:
        raise HTTPException(400, "At least one topic is required")
    bp = dict(sess.blueprint or {})
    # merge onto the existing topic (by key) so fields the editor doesn't
    # send — why, covers — survive a save
    existing = {t.get("key"): t for t in (bp.get("topics") or []) if isinstance(t, dict)}
    merged = []
    # no cap: a requirement's fixed practice pool (70 scenes for a three-level
    # kit, 2026-11-05) rides through this save — the editor saves on send, and
    # a [:12] here silently cut such a pool to twelve scenes
    for t in body.topics:
        base = dict(existing.get(t.key) or {})
        base.update({k: v for k, v in t.model_dump().items() if v is not None or k not in base})
        base["question_bank"] = [q.strip() for q in (t.question_bank or base.get("question_bank") or []) if q and q.strip()][:12]
        merged.append(base)
    bp["topics"] = merged
    if body.coding_challenges is not None:
        bp["coding_challenges"] = body.coding_challenges[:5]
    sess.blueprint = bp
    flag_modified(sess, "blueprint")
    db.commit()
    db.refresh(sess)
    return _hydrate(db, [sess])[0]


class DetailsPatch(BaseModel):
    scheduled_at: Optional[datetime] = None
    clear_schedule: bool = False
    max_questions: Optional[int] = None
    max_duration_min: Optional[int] = None     # explicit override; omit to keep deriving
    coding_enabled: Optional[bool] = None


@router.patch("/{session_id}/details", response_model=SessionOut)
def edit_details(
    session_id: str,
    body: DetailsPatch,
    current: dict = Depends(require("interviews", "create")),
    db: Session = Depends(get_db),
):
    """Change the slot, question count, duration cap and whether the coding
    round runs — everything the invite form set — any time before the
    candidate joins. A schedule change on an invited session moves the
    calendar event too (Google mails the update)."""
    from sqlalchemy.orm.attributes import flag_modified
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    if sess.status not in _EDITABLE:
        raise HTTPException(400, "Details can only be changed before the interview starts")
    settings = get_settings()
    old_slot = sess.scheduled_at
    if body.clear_schedule:
        sess.scheduled_at = None
    elif body.scheduled_at is not None:
        sess.scheduled_at = body.scheduled_at
    if body.max_questions is not None:
        sess.max_questions = max(3, min(30, body.max_questions))
    if body.max_duration_min is not None:
        sess.max_duration_min = max(5, min(120, body.max_duration_min))
    if body.coding_enabled is not None:
        bp = dict(sess.blueprint or {})
        bp["coding_enabled"] = bool(body.coding_enabled)
        sess.blueprint = bp
        flag_modified(sess, "blueprint")
    # keep the candidate's calendar honest when an invited slot moves
    if sess.status == "invited" and sess.gcal_event_id and sess.created_by_id \
            and sess.scheduled_at != old_slot:
        from app.services.calendar import update_event, delete_event
        try:
            if sess.scheduled_at is None:
                delete_event(db, sess.created_by_id, sess.gcal_event_id)
                sess.gcal_event_id = None
            else:
                update_event(db, sess.created_by_id, sess.gcal_event_id,
                             start=sess.scheduled_at,
                             end=sess.scheduled_at + timedelta(minutes=sess.max_duration_min or settings.screener_max_duration_min))
        except Exception:  # noqa: BLE001
            log.warning("screening calendar reschedule failed for %s", sess.id, exc_info=True)
    db.commit()
    db.refresh(sess)
    return _hydrate(db, [sess])[0]


class RegenerateIn(BaseModel):
    steer: Optional[str] = None       # "go deeper on system design", etc.
    keep_mine: bool = True            # recruiter-added topics survive


@router.post("/{session_id}/regenerate", response_model=SessionOut)
def regenerate_blueprint(
    session_id: str,
    body: RegenerateIn,
    current: dict = Depends(require("interviews", "create")),
    db: Session = Depends(get_db),
):
    """Rebuild the AI plan with the current engine (full question bank, JD
    requirements), optionally steered by a recruiter note. Recruiter-authored
    topics and every setting (coding switch, voice…) carry over."""
    from sqlalchemy.orm.attributes import flag_modified
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    if sess.status not in _EDITABLE:
        raise HTTPException(400, "Questions can only be regenerated before the interview starts")
    old = dict(sess.blueprint or {})
    mine = [t for t in (old.get("topics") or []) if isinstance(t, dict) and t.get("source") == "recruiter"] \
        if body.keep_mine else []
    try:
        generate_blueprint(db, sess, steer=body.steer or "", language=old.get("language"), mode=old.get("mode"))
    except Exception:
        log.exception("blueprint regeneration failed for screening %s", sess.id)
        raise HTTPException(502, "AI plan generation failed — try again")
    bp = dict(sess.blueprint or {})
    bp["topics"] = (bp.get("topics") or []) + mine
    for k in ("coding_enabled", "voice", "language", "accommodations", "mode"):
        if k in old:
            bp[k] = old[k]
    sess.blueprint = bp
    flag_modified(sess, "blueprint")
    db.commit()
    db.refresh(sess)
    return _hydrate(db, [sess])[0]


@router.post("/{session_id}/send", response_model=SessionOut)
def send_draft_invite(
    session_id: str,
    current: dict = Depends(require("interviews", "create")),
    db: Session = Depends(get_db),
):
    """Approve the plan and send the invite for a review-mode draft."""
    from app.config import get_settings
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    if sess.status != "draft":
        raise HTTPException(400, f"Cannot send in status {sess.status}")
    cand = db.get(Candidate, sess.candidate_id)
    if not cand or not cand.primary_email:
        raise HTTPException(400, "Candidate has no email")
    _send_invite_email(db, sess, cand,
                       (sess.jd_snapshot or {}).get("title"), get_settings())
    db.commit()
    db.refresh(sess)
    return _hydrate(db, [sess])[0]


@router.post("/{session_id}/resend", response_model=SessionOut)
def resend_invite(
    session_id: str,
    current: dict = Depends(require("interviews", "create")),
    db: Session = Depends(get_db),
):
    """New token + fresh TTL. Old link stops working (hash replaced)."""
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    if sess.status not in ("invited", "expired"):
        raise HTTPException(400, f"Cannot resend in status {sess.status}")
    cand = db.get(Candidate, sess.candidate_id)
    if not cand or not cand.primary_email:
        raise HTTPException(400, "Candidate has no email")

    # Same invite, same link (a new one only if the old has expired). No new
    # row, no new token, no calendar churn — just the email again.
    _send_invite_email(db, sess, cand, (sess.jd_snapshot or {}).get("title"),
                       get_settings(), resend=True)
    db.commit()
    db.refresh(sess)
    return _hydrate(db, [sess])[0]


@router.get("/{session_id}/invite-link")
def invite_link(
    session_id: str,
    current: dict = Depends(require("interviews", "create")),
    db: Session = Depends(get_db),
):
    """The SAME link the candidate holds, for copy-to-WhatsApp (Satish
    2026-09-16: waiting rows need a copy-link beside Resend). The DB stores only
    the token hash, but HS256 is deterministic: re-minting with the stored
    expiry reproduces the token; we prove it by comparing hashes before
    handing it out. Never mints a new link — that is what Resend is for."""
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    if sess.status != "invited" or not sess.invite_expires_at or not sess.invite_token_hash:
        raise HTTPException(400, "Only a waiting invite has a link to copy")
    if sess.invite_expires_at <= datetime.now(timezone.utc):
        raise HTTPException(409, "This link has expired — use Resend to issue a new one")
    token, token_hash = make_invite_token(sess.id, exp=sess.invite_expires_at)
    if token_hash != sess.invite_token_hash:
        raise HTTPException(409, "The emailed link can't be reproduced — use Resend to issue a new one")
    return {"url": f"{get_settings().frontend_url}/screen?token={token}", "expires_at": sess.invite_expires_at}


class ReattemptIn(BaseModel):
    steer: Optional[str] = None       # recruiter note for the new plan
    review: bool = False              # True: hold as a draft to edit first
    scheduled_at: Optional[datetime] = None


_FINISHED = ("completed", "inconclusive", "abandoned", "expired", "cancelled")


def previously_asked(blueprint: Optional[dict], turns: List[str]) -> list[str]:
    """Everything the candidate could have heard last time: what was actually
    asked (turns) first, then the whole planned bank — a question in the bank
    that never came up is still one the model must not lean on again. Pure."""
    seen: list[str] = []
    def add(q):
        if isinstance(q, str) and q.strip() and q.strip() not in seen:
            seen.append(q.strip())
    for q in turns:
        add(q)
    for t in (blueprint or {}).get("topics") or []:
        if not isinstance(t, dict):
            continue
        add(t.get("opening_question"))
        add(t.get("harder_followup"))
        for q in t.get("question_bank") or []:
            add(q)
    return seen


@router.post("/{session_id}/reattempt", response_model=SessionOut, status_code=201)
def reattempt_session(
    session_id: str,
    body: ReattemptIn,
    current: dict = Depends(require("interviews", "create")),
    db: Session = Depends(get_db),
):
    """Re-invite the same candidate for the same requirement as attempt N+1.

    A fresh session, a fresh plan that is told what was asked before so the
    questions come back different, the same resume and reference photo, and
    the previous report untouched on file. The invite goes out immediately
    unless `review` holds it as a draft. BD is copied on the notification —
    a re-invite is a hiring decision someone should see."""
    from sqlalchemy.orm.attributes import flag_modified
    from app.services.notifications import notify
    from app.services.screening import screen_parties, screen_context
    src = db.get(ScreeningSession, session_id)
    if not src or src.deleted_at:
        raise HTTPException(404, "Screening not found")
    if src.status not in _FINISHED:
        raise HTTPException(400, f"Only a finished screening can be re-attempted (this one is {src.status})")
    cand = db.query(Candidate).filter(
        Candidate.id == src.candidate_id, Candidate.deleted_at.is_(None)).first()
    if not cand or not cand.primary_email:
        raise HTTPException(400, "Candidate has no email")
    jd = None
    if src.jd_id:
        jd = db.get(JobDescription, src.jd_id)
        if jd and jd.deleted_at:
            jd = None

    _guard_live_duplicate(db, cand, src.jd_id)

    prior = (db.query(ScreeningSession)
             .filter(ScreeningSession.candidate_id == cand.id,
                     ScreeningSession.jd_id == src.jd_id,
                     ScreeningSession.deleted_at.is_(None)).count())
    settings = get_settings()
    old_bp = dict(src.blueprint or {})
    sess = ScreeningSession(
        candidate_id=cand.id,
        jd_id=src.jd_id,
        status="draft",
        attempt_no=prior + 1,
        resume_text=src.resume_text,
        resume_document_id=src.resume_document_id,
        # Re-snapshot from the live JD when it still exists — a requirement
        # edited since attempt 1 should drive attempt 2; fall back to the old
        # snapshot when the JD is gone.
        jd_snapshot=(
            {"title": jd.title, "description": jd.description,
             "required_skills": jd.required_skills, "nice_to_have_skills": jd.nice_to_have_skills,
             "seniority": jd.seniority, "years_min": jd.years_of_experience_min,
             "years_max": jd.years_of_experience_max} if jd else src.jd_snapshot
        ),
        max_duration_min=src.max_duration_min,
        max_questions=src.max_questions,
        scheduled_at=body.scheduled_at,
        created_by_id=current["id"],
    )
    db.add(sess)
    db.flush()

    # The reference photo enables the lobby identity check; copy the bytes to
    # the new session's key rather than sharing a row — retention sweeps delete
    # by row, and a shared object would vanish under the survivor.
    ref = (db.query(ScreeningMedia)
           .filter_by(session_id=src.id, kind="reference")
           .filter(ScreeningMedia.deleted_at.is_(None)).first())
    if ref:
        try:
            praw = s3svc.get_object_bytes(ref.s3_key)
            ref_key = f"screenings/{sess.id}/reference.jpg"
            s3svc.put_object_bytes(ref_key, praw, ref.content_type or "image/jpeg")
            db.add(ScreeningMedia(
                session_id=sess.id, kind="reference", chunk_seq=0, s3_key=ref_key,
                content_type=ref.content_type or "image/jpeg", size_bytes=len(praw),
                expires_at=datetime.now(timezone.utc) + _td(days=settings.screener_media_retention_days),
            ))
        except Exception:
            log.warning("reattempt %s: could not carry the reference photo over", sess.id)

    asked = [q for (q,) in db.query(ScreeningTurn.question_text)
             .filter(ScreeningTurn.session_id == src.id, ScreeningTurn.question_text.isnot(None))
             .order_by(ScreeningTurn.seq).all()]
    try:
        generate_blueprint(db, sess, steer=body.steer or "", avoid=previously_asked(old_bp, asked),
                           language=(old_bp or {}).get("language"), mode=(old_bp or {}).get("mode"))
    except Exception:
        log.exception("blueprint generation failed for reattempt %s", sess.id)
        raise HTTPException(502, "AI plan generation failed — try again")
    bp = dict(sess.blueprint or {})
    for k in ("coding_enabled", "voice", "language", "accommodations", "mode"):
        if k in old_bp:
            bp[k] = old_bp[k]
    sess.blueprint = bp
    flag_modified(sess, "blueprint")

    if not body.review:
        _send_invite_email(db, sess, cand, (sess.jd_snapshot or {}).get("title"), settings)

    # Tell the recruiter's chain and BD. Previous outcome in the mail so nobody
    # has to open the old report to know why this is happening.
    prev_score = f"{src.overall_score:.1f}/10" if src.overall_score is not None else src.status
    prev = f"{prev_score} — {src.recommendation}" if src.recommendation else prev_score
    ctx = screen_context(db, sess); ctx.pop("_ist", None)
    ctx.update({"attempt": str(sess.attempt_no), "previous": prev})
    role = ctx.get("role") or ""
    details = [("Attempt", f"{sess.attempt_no} of {sess.attempt_no}")]
    if role:
        details.insert(0, ("Role", role))
    details.append(("Previous attempt", f"{prev} · {src.created_at:%d %b}" if src.created_at else prev))
    details.append(("Re-invited by", ctx.get("recruiter") or "a recruiter"))
    if body.steer and body.steer.strip():
        details.append(("Steer for the new plan", body.steer.strip()[:200]))
    try:
        notify(
            db, user_ids=[], actor_id=current["id"], kind="ai_screen_reattempt",
            title=f"{ctx.get('candidate')} re-invited — attempt {sess.attempt_no}",
            body=f"Previous attempt: {prev}. New questions; the earlier report stays on file.",
            entity_type="screening", entity_id=sess.id,
            also_email=True, email_link_path=f"/admin/screener/view?id={sess.id}",
            email_details=details, email_dedupe_key=f"reattempt:{sess.id}",
            party_targets=screen_parties(db, sess), email_context=ctx, bd_copy=True,
        )
    except Exception:
        log.exception("reattempt %s: notification failed", sess.id)

    db.commit()
    db.refresh(sess)
    return _hydrate(db, [sess])[0]


class DecisionIn(BaseModel):
    decision: str            # proceed | hold | reject
    note: Optional[str] = None
    # Hold has a consequence (Satish 2026-09-16): a reason and a revisit date.
    # On that date the report returns to the recruiter's queue.
    hold_reason: Optional[str] = None
    revisit_at: Optional[datetime] = None


class SendProbesIn(BaseModel):
    to_email: str
    note: Optional[str] = None


@router.post("/{session_id}/send-probes")
def send_probes(
    session_id: str,
    body: SendProbesIn,
    current: dict = Depends(require("interviews", "view")),
    db: Session = Depends(get_db),
):
    """Hand the AI's next-round questions to the human interviewer by email
    (Satish 2026-09-16: 'Probe next round stops at the drawer'). Sends the
    probes plus the not-probed requirements' suggested questions."""
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    to = (body.to_email or "").strip().lower()
    if "@" not in to or "." not in to.split("@")[-1]:
        raise HTTPException(400, "Enter the interviewer's email address")
    rep = sess.report or {}
    probes = [p for p in (rep.get("next_round_probes") or []) if isinstance(p, str) and p.strip()]
    for m in ((rep.get("jd_fit") or {}).get("missed_questions") or []):
        q = (m or {}).get("suggested_question")
        if q and q not in probes:
            probes.append(q)
    if not probes:
        raise HTTPException(400, "This report has no next-round questions to send")
    cand = db.get(Candidate, sess.candidate_id)
    who = (cand.full_name if cand else None) or (cand.primary_email if cand else "the candidate")
    role = sess.jd_snapshot.get("title") if isinstance(sess.jd_snapshot, dict) else None
    sender = db.get(User, current["id"])
    details = [(f"Q{i}", q) for i, q in enumerate(probes, 1)]
    if sess.overall_score is not None:
        details.insert(0, ("AI screening", f"{sess.overall_score:.1f}/10" + (f" · {sess.recommendation}" if sess.recommendation else "")))
    html, text = render_notification(
        heading=f"Next-round questions for {who}",
        lead=(f"{sender.name if sender else 'A colleague'} is passing you the AI screener's suggested probes for {who}"
              + (f" ({role})" if role else "") + ". They target what the screening could not verify."),
        details=details,
        note=body.note.strip() if body.note and body.note.strip() else None,
        note_label=f"From {sender.name}" if sender and body.note and body.note.strip() else "Note",
        cta_url=f"{get_settings().frontend_url}/admin/screener/view?id={sess.id}",
        cta_label="Open the screening report",
        kind_label="AI Screener",
    )
    queue_email(
        db, kind="ai_screen_probes", to_email=to,
        subject=f"Interview questions for {who}" + (f" — {role}" if role else ""),
        html=html, text=text, from_name=sender.name if sender else None, reply_to=sender.email if sender else None,
        entity_type="screening", entity_id=sess.id,
        dedupe_key=f"ai-screen-probes:{sess.id}:{to}:{datetime.now(timezone.utc).isoformat()}",
    )
    db.commit()
    return {"sent_to": to, "questions": len(probes)}


@router.post("/{session_id}/decide", response_model=SessionOut)
def decide_session(
    session_id: str,
    body: DecisionIn,
    current: dict = Depends(require("interviews", "edit")),
    db: Session = Depends(get_db),
):
    """The human call on a screened candidate, from the list row (Satish
    2026-09-02: 'Decide inline'). Any recruiter who can edit interviews may
    decide — it used to demand org-wide scope, which hid the buttons from the
    very recruiters the decision belongs to (2026-09-11). Writes to the SAME InterviewReport the
    report queue reviews — status approved, recommendation = the decision,
    approver + note + step log — so Report Management stays the audit trail
    and nothing is decided twice."""
    from app.models.interview import InterviewReport
    from app.routers.interview_reports import _log
    if body.decision not in ("proceed", "hold", "reject"):
        raise HTTPException(status_code=400, detail="decision must be proceed, hold or reject")
    sess = db.query(ScreeningSession).filter(
        ScreeningSession.id == session_id, ScreeningSession.deleted_at.is_(None)).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    if not sess.interview_report_id:
        raise HTTPException(status_code=400, detail="No report has been filed for this interview yet")
    ir = db.get(InterviewReport, sess.interview_report_id)
    if ir is None or ir.deleted_at:
        raise HTTPException(status_code=400, detail="The filed report is gone — decide from Report Management")
    if ir.status not in ("pending", "needs_revision"):
        raise HTTPException(status_code=409, detail=f"Already decided ({ir.recommendation or ir.status})")
    now = datetime.now(timezone.utc)
    cf = dict(ir.custom_fields or {})
    if body.decision == "hold":
        reason = (body.hold_reason or body.note or "").strip()
        if not reason:
            raise HTTPException(status_code=400, detail="Say why this candidate is on hold — the note is shown when the report comes back")
        revisit = body.revisit_at or (now + timedelta(days=7))
        if revisit.tzinfo is None:
            revisit = revisit.replace(tzinfo=timezone.utc)
        if revisit <= now:
            raise HTTPException(status_code=400, detail="The revisit date must be in the future")
        cf.update({"hold_reason": reason, "revisit_at": revisit.isoformat(), "revisited": False,
                   "held_at": now.isoformat(), "hold_count": int(cf.get("hold_count") or 0) + 1})
    else:
        cf.pop("revisit_at", None); cf.pop("revisited", None)
    ir.status = "approved"
    ir.recommendation = body.decision
    ir.approver_id = current["id"]
    ir.approver_feedback = body.note or (body.hold_reason if body.decision == "hold" else None)
    ir.reviewed_at = now
    ir.custom_fields = cf
    _log(db, ir.id, "approved", current["id"],
         note=f"Decision: {body.decision}"
              + (f" — {body.hold_reason}" if body.decision == "hold" and body.hold_reason else "")
              + (f" · revisit {cf['revisit_at'][:10]}" if body.decision == "hold" else "")
              + (f" — {body.note}" if body.note else ""))
    db.commit(); db.refresh(sess)
    return _hydrate(db, [sess])[0]


@router.post("/{session_id}/finalize", response_model=SessionOut)
def finalize_parked(
    session_id: str,
    force: bool = False,
    current: dict = Depends(require("interviews", "edit")),
    db: Session = Depends(get_db),
):
    """Score what we have. For a session the candidate never came back to
    (dropped call, closed tab): run the same scoring pass a clean ending gets.
    Refused while session_is_live() (recent turn, or an open coding exercise)
    unless forced — you would be scoring someone mid-sentence."""
    from app.services.screening import finalize_session, session_is_live
    from app.models.screening import ScreeningTurn
    sess = db.query(ScreeningSession).filter(
        ScreeningSession.id == session_id, ScreeningSession.deleted_at.is_(None)).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    if sess.status != "in_progress":
        raise HTTPException(status_code=400, detail="Only a parked (in progress) interview can be scored early")
    if not force and session_is_live(sess):
        raise HTTPException(status_code=409, detail="This interview is still live (recent activity or an open coding exercise)")
    answered = db.query(ScreeningTurn).filter(
        ScreeningTurn.session_id == sess.id, ScreeningTurn.answer_text.isnot(None),
        ScreeningTurn.answer_text != "").count()
    if answered == 0:
        raise HTTPException(status_code=400, detail="Nothing to score — the candidate never answered")
    finalize_session(db, sess)
    sess.outcome_reason = (sess.outcome_reason or "") + (" " if sess.outcome_reason else "") + \
        f"Scored early by {current.get('name') or 'HR'} — the candidate did not return to finish."
    sess.invite_token_hash = None
    db.commit(); db.refresh(sess)
    return _hydrate(db, [sess])[0]


@router.post("/{session_id}/cancel", response_model=SessionOut)
def cancel_session(
    session_id: str,
    current: dict = Depends(require("interviews", "edit")),
    db: Session = Depends(get_db),
):
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at:
        raise HTTPException(404, "Screening not found")
    if sess.status not in _LIVE:
        raise HTTPException(400, f"Cannot cancel in status {sess.status}")
    sess.status = "cancelled"
    sess.invite_token_hash = None  # kill the link immediately
    # pull the invite off the candidate's calendar too
    if sess.gcal_event_id and sess.created_by_id:
        from app.services.calendar import delete_event
        try:
            delete_event(db, sess.created_by_id, sess.gcal_event_id)
            sess.gcal_event_id = None
        except Exception:  # noqa: BLE001
            log.warning("screening calendar delete failed for %s", sess.id, exc_info=True)
    db.commit()
    db.refresh(sess)
    return _hydrate(db, [sess])[0]
