"""Partner API — /api/v1 (its own OpenAPI docs at /api/v1/docs).

Built for LEJC (2026-12-03): their SaJaG app schedules practice calls from its
own screens and shows the report there. One call in, one report out; the
engine, the lobby, the recording and the grading stay ours.

    GET  /v1/me                              the key: name, scopes, limits
    GET  /v1/templates                       the requirements that hold a practice plan
    POST /v1/sessions                        set up a call → join_url (no email is sent)
    GET  /v1/sessions                        list, filter by external_id / status / since
    GET  /v1/sessions/{id}                   one call, with the report once it has finished
    PATCH /v1/sessions/{id}                  change the window, length, language or voice (while invited)
    POST /v1/sessions/{id}/replace           same person, another round; the open call is cancelled
    DELETE /v1/sessions/{id}                 cancel an open call
    POST /v1/sessions/{id}/join-link         the person's link again (fresh one if it has expired)
    POST /v1/sessions/{id}/report-link       a 15-minute link to the report page, for their UI
    GET  /v1/sessions/{id}/report.pdf        the PDF

Keys: app.auth.api_keys — Bearer, hashed at rest, scoped (sessions:write,
sessions:read, reports:read), 600 requests a minute. A key sees only the
sessions created through the API, never the recruiters' own. `Idempotency-Key`
on the two creating calls makes a retry return the first answer.

Errors are FastAPI's shape, {"detail": "..."}: 400 bad input, 401 key,
403 scope, 404 unknown id or template, 409 the person already has an open
call on that template (detail carries session_id), 410 cancelled/finished,
422 schema, 429 rate limit, 502 the plan could not be generated.
"""
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.auth.api_keys import RATE_LIMIT, require_scope
from app.config import get_settings
from app.database import get_db
from app.models.api_key import ApiIdempotency, ApiKey
from app.models.candidate import Candidate
from app.models.jd import JobDescription
from app.models.screening import ScreeningSession
from app.routers.careers import _EMAIL_RE
from app.routers.practice_links import LANGUAGES, VOICES, _aware, _same_person
from app.routers.screenings import _guard_live_duplicate
from app.services.candidate_duplicates import normalize_phone
from app.services.screening import generate_blueprint
from app.services.screening_tokens import hash_token, make_invite_token, make_share_token

log = logging.getLogger(__name__)

SOURCE = "api"
LIVE = ("draft", "invited", "in_progress")
FINISHED = ("completed", "inconclusive", "abandoned")
REPORT_LINK_MINUTES = 15

v1_app = FastAPI(
    title="Acme One · Practice API",
    version="1.0",
    description=(
        "Schedule AI practice calls from your own app and read the coaching report back.\n\n"
        "Authenticate every call with `Authorization: Bearer bk_live_…`. "
        "All times are ISO-8601 in UTC. Errors come back as `{\"detail\": \"…\"}`."
    ),
    docs_url="/docs", redoc_url=None, openapi_url="/openapi.json",
)


# ---------------------------------------------------------------- schemas

class MeOut(BaseModel):
    name: str
    scopes: list[str]
    rate_limit_per_minute: int
    created_at: datetime
    expires_at: Optional[datetime]


class TemplateOut(BaseModel):
    code: str = Field(..., description="Pass this as `template` when creating a session")
    title: str
    language: Optional[str] = None
    duration_min: Optional[int] = None
    scenes: int = Field(..., description="Objections in the pool; a call raises as many as its length allows")
    stages: list[str] = []
    updated_at: Optional[datetime] = None


class CallerIn(BaseModel):
    external_id: Optional[str] = Field(None, max_length=200, description="Your own id for the person; matched first")
    name: str = Field(..., min_length=2, max_length=120)
    phone: Optional[str] = Field(None, max_length=32)
    email: Optional[str] = Field(None, max_length=254)
    organisation: Optional[str] = Field(None, max_length=120)


class WindowIn(BaseModel):
    from_: Optional[datetime] = Field(None, alias="from", description="The room opens 10 minutes before this; omit for 'any time'")
    to: Optional[datetime] = Field(None, description="The link stops working after this; default 7 days from now")

    model_config = {"populate_by_name": True}


Language = Literal["Hindi", "Hinglish", "English"]
Voice = Literal["auto", "arjun", "kiara", "matthew", "tiffany", "amy"]


class SessionCreate(BaseModel):
    caller: CallerIn
    template: str = Field(..., description="A `code` from GET /v1/templates")
    language: Optional[Language] = None
    voice: Optional[Voice] = None
    duration_min: Optional[int] = Field(None, ge=5, le=45)
    window: Optional[WindowIn] = None


class SessionPatch(BaseModel):
    language: Optional[Language] = None
    voice: Optional[Voice] = None
    duration_min: Optional[int] = Field(None, ge=5, le=45)
    window: Optional[WindowIn] = None


class ReplaceIn(BaseModel):
    template: str
    language: Optional[Language] = None
    voice: Optional[Voice] = None
    duration_min: Optional[int] = Field(None, ge=5, le=45)
    window: Optional[WindowIn] = None


class CallerOut(BaseModel):
    id: str
    external_id: Optional[str]
    name: str
    phone: Optional[str]
    email: Optional[str]
    organisation: Optional[str]


class WindowOut(BaseModel):
    from_: Optional[datetime] = Field(None, alias="from")
    to: Optional[datetime]

    model_config = {"populate_by_name": True}


class SessionOut(BaseModel):
    id: str
    status: str = Field(..., description="invited · in_progress · completed · inconclusive · expired · abandoned · cancelled")
    template: Optional[str]
    template_title: Optional[str]
    caller: CallerOut
    language: Optional[str]
    voice: Optional[str]
    duration_min: Optional[int]
    window: WindowOut
    join_url: Optional[str] = Field(None, description="The person's own link into the call; present while the call is open")
    attempt_no: int
    replaces_session_id: Optional[str] = None
    replaced_by_session_id: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime]
    started_at: Optional[datetime]
    ended_at: Optional[datetime]
    duration_sec: Optional[int]
    outcome_reason: Optional[str] = None
    report: Optional[dict[str, Any]] = Field(None, description="The coaching report, once the call has finished")


class SessionList(BaseModel):
    items: list[SessionOut]
    total: int
    page: int
    limit: int


class ReportLinkOut(BaseModel):
    url: str
    expires_at: datetime


class JoinLinkOut(BaseModel):
    join_url: str
    expires_at: datetime
    renewed: bool = Field(False, description="True when a new link was minted; the previous one no longer works")


# ---------------------------------------------------------------- helpers

def _jd_by_code(db: Session, code: str) -> JobDescription:
    jd = (db.query(JobDescription)
          .filter(func.lower(JobDescription.code) == (code or "").strip().lower(),
                  JobDescription.deleted_at.is_(None)).first())
    plan = jd.interview_plan if jd and isinstance(jd.interview_plan, dict) else {}
    if not jd or plan.get("kind") != "practice":
        codes = [t.code for t in _templates(db)]
        raise HTTPException(404, {"message": f"Unknown template '{code}'", "valid": codes})
    if jd.status != "open":
        raise HTTPException(410, f"Template '{jd.code}' is {jd.status}")
    return jd


def _templates(db: Session) -> list[TemplateOut]:
    rows = (db.query(JobDescription)
            .filter(JobDescription.deleted_at.is_(None), JobDescription.status == "open",
                    JobDescription.interview_plan.isnot(None))
            .order_by(JobDescription.title).all())
    out = []
    for jd in rows:
        plan = jd.interview_plan if isinstance(jd.interview_plan, dict) else {}
        if plan.get("kind") != "practice":
            continue
        scenes = [t for t in (plan.get("topics") or []) if isinstance(t, dict) and (t.get("opening_question") or "").strip()]
        out.append(TemplateOut(
            code=jd.code, title=jd.title, language=plan.get("language"),
            duration_min=plan.get("duration_min"), scenes=len(scenes),
            stages=[str(s.get("label") or s.get("key")) for s in (plan.get("stages") or []) if isinstance(s, dict)],
            updated_at=jd.updated_at,
        ))
    return out


def _clean_caller(c: CallerIn) -> dict:
    name = " ".join((c.name or "").split())[:120]
    phone = (c.phone or "").strip()[:32] or None
    phone_norm = normalize_phone(phone) if phone else None
    if phone and (not phone_norm or len(phone_norm) < 10):
        raise HTTPException(400, "caller.phone must carry at least 10 digits")
    email = (c.email or "").strip().lower() or None
    if email and not _EMAIL_RE.match(email):
        # A partner's account key is not always an address: SaJaG's phone-only
        # accounts are keyed by their number ("+919876543210") and it arrived
        # here as the email, failing every such person with a 400 (2026-12-10).
        # With a phone to reach them on, a non-address is simply no email.
        if not phone:
            raise HTTPException(400, "caller.email is not a valid address")
        email = None
    if not phone and not email:
        raise HTTPException(400, "caller needs a phone or an email")
    return {"external_id": (c.external_id or "").strip() or None, "full_name": name, "phone": phone,
            "phone_norm": phone_norm, "email": email,
            "organisation": " ".join((c.organisation or "").split())[:120] or None}


def _find_or_create_caller(db: Session, f: dict, created_by_id: Optional[str]) -> Candidate:
    """external_id first, then email, then phone + a name that agrees. Blanks
    are filled, nothing a coordinator typed is overwritten."""
    q = db.query(Candidate).filter(Candidate.deleted_at.is_(None))
    cand = None
    if f["external_id"]:
        cand = q.filter(Candidate.external_id == f["external_id"]).order_by(Candidate.created_at.asc()).first()
    if not cand and f["email"]:
        cand = q.filter(func.lower(Candidate.primary_email) == f["email"]).order_by(Candidate.created_at.asc()).first()
    if not cand and f["phone_norm"]:
        for row in q.filter(Candidate.phone_norm == f["phone_norm"]).order_by(Candidate.created_at.asc()).all():
            if _same_person(row.full_name, f["full_name"]):
                cand = row
                break
    if cand:
        if not cand.external_id and f["external_id"]:
            cand.external_id = f["external_id"]
        if not cand.primary_email and f["email"]:
            cand.primary_email = f["email"]
        if not cand.primary_phone and f["phone"]:
            cand.primary_phone, cand.phone_norm = f["phone"], f["phone_norm"]
        if not cand.current_company and f["organisation"]:
            cand.current_company = f["organisation"]
        return cand
    cand = Candidate(
        external_id=f["external_id"], full_name=f["full_name"], primary_email=f["email"],
        primary_phone=f["phone"], phone_norm=f["phone_norm"], current_company=f["organisation"],
        source=SOURCE, created_by=created_by_id,
    )
    db.add(cand)
    db.flush()
    return cand


def _window(w: Optional[WindowIn], now: datetime) -> tuple[Optional[datetime], datetime]:
    """(scheduled_at, invite_expires_at)."""
    start = _aware(w.from_) if w and w.from_ else None
    end = _aware(w.to) if w and w.to else None
    if start and start < now - timedelta(minutes=10):
        start = None                      # a window that already opened = any time
    if end is None:
        end = (start or now) + timedelta(days=get_settings().screener_invite_ttl_days)
    if end <= now:
        raise HTTPException(400, "window.to is in the past")
    if start and end <= start:
        raise HTTPException(400, "window.to must be after window.from")
    return start, end


def _minutes(jd: JobDescription, asked: Optional[int]) -> int:
    plan = jd.interview_plan if isinstance(jd.interview_plan, dict) else {}
    m = asked or plan.get("duration_min") or get_settings().screener_max_duration_min
    return max(5, min(45, int(m)))


def _mint(sess: ScreeningSession, exp: datetime, now: datetime) -> None:
    token, token_hash = make_invite_token(sess.id, exp=exp)
    sess.invite_token_hash = token_hash
    sess.invite_sent_at = now            # handed over through the API; no email goes out
    sess.invite_expires_at = exp
    sess.status = "invited"


def _plan(db: Session, sess: ScreeningSession, *, language: Optional[str], voice: Optional[str]) -> None:
    try:
        generate_blueprint(db, sess, language=language, mode="practice")
    except Exception:
        db.rollback()
        log.exception("api: blueprint failed for session %s", sess.id)
        raise HTTPException(502, "Could not set up the call right now — try again in a minute")
    bp = dict(sess.blueprint or {})
    bp["coding_enabled"] = False
    if voice and voice != "auto":
        bp["voice"] = voice
    elif voice == "auto":
        bp.pop("voice", None)
    if language:
        bp["language"] = language
    bp["via_api"] = True
    sess.blueprint = bp
    flag_modified(sess, "blueprint")


def _create(db: Session, key: ApiKey, cand: Candidate, jd: JobDescription, *, language: Optional[str],
            voice: Optional[str], duration_min: Optional[int], window: Optional[WindowIn],
            replaces: Optional[ScreeningSession] = None) -> ScreeningSession:
    _guard_live_duplicate(db, cand, jd.id)
    now = datetime.now(timezone.utc)
    start, end = _window(window, now)
    minutes = _minutes(jd, duration_min)
    attempts = (db.query(ScreeningSession)
                .filter(ScreeningSession.candidate_id == cand.id, ScreeningSession.jd_id == jd.id).count())
    sess = ScreeningSession(
        candidate_id=cand.id, jd_id=jd.id, status="draft", attempt_no=attempts + 1,
        jd_snapshot={
            "title": jd.title, "description": jd.description,
            "required_skills": jd.required_skills, "nice_to_have_skills": jd.nice_to_have_skills,
            "seniority": jd.seniority, "years_min": jd.years_of_experience_min, "years_max": jd.years_of_experience_max,
        },
        max_duration_min=minutes, max_questions=max(3, min(30, round(minutes / 3))),
        scheduled_at=start, created_by_id=key.created_by_id, api_key_id=key.id,
        replaces_session_id=replaces.id if replaces else None,
    )
    db.add(sess)
    db.flush()
    _plan(db, sess, language=language, voice=voice)
    _mint(sess, end, now)
    return sess


def _join_url(sess: ScreeningSession) -> Optional[str]:
    """The link is never stored (only its hash); HS256 is deterministic, so
    re-minting with the same expiry reproduces it. A hash mismatch means a
    recruiter re-sent from the admin screen — then there is no link to give."""
    if sess.status not in ("invited", "in_progress") or not sess.invite_token_hash or not sess.invite_expires_at:
        return None
    exp = _aware(sess.invite_expires_at)
    if exp < datetime.now(timezone.utc):
        return None
    token, h = make_invite_token(sess.id, exp=exp)
    return f"{get_settings().frontend_url}/screen?token={token}" if h == sess.invite_token_hash else None


def _report(sess: ScreeningSession) -> Optional[dict]:
    if sess.status not in FINISHED or not sess.report:
        return None
    rep = sess.report or {}
    c = rep.get("coaching") or {}
    comm = (rep.get("communication") or {}).get("assessment") or {}
    return {
        "score": sess.overall_score,
        "readiness": c.get("readiness"),
        "verdict": c.get("verdict"),
        "summary": sess.summary,
        "strengths": rep.get("strengths") or [],
        "top_fixes": c.get("top_fixes") or [],
        "facts": {"covered": c.get("facts_covered"), "total": c.get("facts_total"), "items": c.get("pitch_points") or []},
        "objections": {"raised": c.get("objections_raised"), "handled": c.get("objections_handled"),
                       "items": c.get("objections") or []},
        "asks": {"made": c.get("asks_made"), "total": c.get("asks_total"), "items": c.get("asks") or []},
        "closing": c.get("closing") or {},
        "red_flags": c.get("red_flags") or [],
        "rounds": c.get("rounds") or [],
        "category_scores": c.get("category_scores") or [],
        "unsupported_claims": c.get("unsupported_claims") or [],
        "communication": {"score": comm.get("score"), "level": comm.get("level"), "summary": comm.get("summary")} if comm else None,
        "language": (sess.blueprint or {}).get("language"),
        "generated_at": rep.get("generated_at"),
    }


def _status(sess: ScreeningSession) -> str:
    if sess.status == "invited":
        exp = _aware(sess.invite_expires_at)
        if exp and exp < datetime.now(timezone.utc):
            return "expired"
    return sess.status


def _out(db: Session, rows: list[ScreeningSession], *, with_report: bool) -> list[SessionOut]:
    if not rows:
        return []
    cands = {c.id: c for c in db.query(Candidate).filter(Candidate.id.in_({r.candidate_id for r in rows})).all()}
    jd_ids = {r.jd_id for r in rows if r.jd_id}
    jds = {j.id: j for j in db.query(JobDescription).filter(JobDescription.id.in_(jd_ids)).all()} if jd_ids else {}
    ids = [r.id for r in rows]
    replaced_by = dict(db.query(ScreeningSession.replaces_session_id, ScreeningSession.id)
                       .filter(ScreeningSession.replaces_session_id.in_(ids)).all())
    out = []
    for r in rows:
        c = cands.get(r.candidate_id)
        j = jds.get(r.jd_id) if r.jd_id else None
        bp = r.blueprint or {}
        out.append(SessionOut(
            id=r.id, status=_status(r), template=j.code if j else None,
            template_title=j.title if j else (r.jd_snapshot or {}).get("title"),
            caller=CallerOut(id=c.id if c else r.candidate_id, external_id=c.external_id if c else None,
                             name=c.full_name if c else "", phone=c.primary_phone if c else None,
                             email=c.primary_email if c else None, organisation=c.current_company if c else None),
            language=bp.get("language"), voice=bp.get("voice") or "auto", duration_min=r.max_duration_min,
            window=WindowOut(**{"from": r.scheduled_at, "to": r.invite_expires_at}),
            join_url=_join_url(r), attempt_no=r.attempt_no,
            replaces_session_id=r.replaces_session_id, replaced_by_session_id=replaced_by.get(r.id),
            created_at=r.created_at, updated_at=r.updated_at, started_at=r.started_at, ended_at=r.ended_at,
            duration_sec=r.duration_sec, outcome_reason=r.outcome_reason,
            report=_report(r) if with_report else None,
        ))
    return out


def _load(db: Session, session_id: str) -> ScreeningSession:
    sess = db.get(ScreeningSession, session_id)
    if not sess or sess.deleted_at or not sess.api_key_id:
        raise HTTPException(404, "Session not found")
    return sess


def _body_hash(body: BaseModel) -> str:
    return hashlib.sha256(json.dumps(body.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()


def _idem_lookup(db: Session, key: ApiKey, idem: Optional[str], body: BaseModel) -> Optional[ApiIdempotency]:
    if not idem:
        return None
    row = db.get(ApiIdempotency, (key.id, idem))
    if row and row.request_hash != _body_hash(body):
        raise HTTPException(422, "Idempotency-Key was already used with a different request body")
    return row


def _idem_store(db: Session, key: ApiKey, idem: Optional[str], body: BaseModel, status: int, payload: BaseModel) -> None:
    if idem:
        db.add(ApiIdempotency(api_key_id=key.id, idem_key=idem, request_hash=_body_hash(body),
                              status_code=status, body=payload.model_dump(mode="json", by_alias=True)))


# ---------------------------------------------------------------- routes

@v1_app.get("/me", response_model=MeOut, tags=["Keys"])
def me(key: ApiKey = Depends(require_scope("sessions:read"))):
    return MeOut(name=key.name, scopes=list(key.scopes or []), rate_limit_per_minute=RATE_LIMIT[0],
                 created_at=key.created_at, expires_at=key.expires_at)


@v1_app.get("/templates", response_model=list[TemplateOut], tags=["Templates"])
def list_templates(key: ApiKey = Depends(require_scope("sessions:read")), db: Session = Depends(get_db)):
    """The rounds you can schedule: every open requirement that carries a
    practice plan. Templates are set up on the Acme side."""
    return _templates(db)


@v1_app.post("/sessions", response_model=SessionOut, status_code=201, tags=["Sessions"])
def create_session(body: SessionCreate, response: Response,
                   idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key", max_length=128),
                   key: ApiKey = Depends(require_scope("sessions:write")), db: Session = Depends(get_db)):
    """Set up a practice call. The answer carries `join_url`; send it to the
    person yourself (WhatsApp, your app) — no email goes out from here.
    One open call per person per template: a second create returns 409 with
    the open session's id. Send `Idempotency-Key` to make retries safe."""
    prior = _idem_lookup(db, key, idempotency_key, body)
    if prior:
        response.status_code = prior.status_code
        return SessionOut.model_validate(prior.body)
    jd = _jd_by_code(db, body.template)
    f = _clean_caller(body.caller)
    cand = _find_or_create_caller(db, f, key.created_by_id)
    sess = _create(db, key, cand, jd, language=body.language, voice=body.voice,
                   duration_min=body.duration_min, window=body.window)
    db.commit()
    db.refresh(sess)
    out = _out(db, [sess], with_report=False)[0]
    _idem_store(db, key, idempotency_key, body, 201, out)
    db.commit()
    log.info("api %s: session %s for %s on %s", key.name, sess.id, cand.id, jd.code)
    return out


@v1_app.get("/sessions", response_model=SessionList, tags=["Sessions"])
def list_sessions(external_id: Optional[str] = None, status: Optional[str] = None, template: Optional[str] = None,
                  since: Optional[datetime] = Query(None, description="Only sessions updated at or after this time"),
                  page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=200),
                  key: ApiKey = Depends(require_scope("sessions:read")), db: Session = Depends(get_db)):
    """Sessions created through the API, newest change first. Reports are not
    in the list — read one session for its report. Poll with `since` set to
    the `updated_at` you last saw."""
    q = db.query(ScreeningSession).filter(ScreeningSession.api_key_id.isnot(None),
                                          ScreeningSession.deleted_at.is_(None))
    if external_id:
        ids = [c.id for c in db.query(Candidate.id).filter(Candidate.external_id == external_id.strip()).all()]
        q = q.filter(ScreeningSession.candidate_id.in_(ids or ["-"]))
    if status:
        wanted = {s.strip() for s in status.split(",") if s.strip()}
        if "expired" in wanted:
            wanted.add("invited")        # expiry is derived; filtered below
        q = q.filter(ScreeningSession.status.in_(wanted))
    if template:
        jd = db.query(JobDescription).filter(func.lower(JobDescription.code) == template.strip().lower()).first()
        q = q.filter(ScreeningSession.jd_id == (jd.id if jd else "-"))
    if since:
        q = q.filter(ScreeningSession.updated_at >= _aware(since))
    total = q.count()
    rows = q.order_by(ScreeningSession.updated_at.desc()).offset((page - 1) * limit).limit(limit).all()
    items = _out(db, rows, with_report=False)
    if status:
        wanted = {s.strip() for s in status.split(",") if s.strip()}
        items = [i for i in items if i.status in wanted]
    return SessionList(items=items, total=total, page=page, limit=limit)


@v1_app.get("/sessions/{session_id}", response_model=SessionOut, tags=["Sessions"])
def get_session(session_id: str, key: ApiKey = Depends(require_scope("sessions:read")), db: Session = Depends(get_db)):
    """One session. `report` is filled once the status is completed (or
    inconclusive / abandoned, when `outcome_reason` says why)."""
    return _out(db, [_load(db, session_id)], with_report=True)[0]


@v1_app.patch("/sessions/{session_id}", response_model=SessionOut, tags=["Sessions"])
def patch_session(session_id: str, body: SessionPatch,
                  key: ApiKey = Depends(require_scope("sessions:write")), db: Session = Depends(get_db)):
    """Reschedule or re-tune a call that has not started. A new `window.to`
    re-mints the link, so read `join_url` from the answer and send it again.
    A language change draws a fresh plan in that language."""
    sess = _load(db, session_id)
    if sess.status not in ("draft", "invited"):
        raise HTTPException(410, f"Session is {sess.status}; only a call that has not started can be changed")
    now = datetime.now(timezone.utc)
    bp = dict(sess.blueprint or {})
    if body.language and body.language != bp.get("language"):
        _plan(db, sess, language=body.language, voice=body.voice or bp.get("voice"))
    elif body.voice:
        if body.voice == "auto":
            bp.pop("voice", None)
        else:
            bp["voice"] = body.voice
        sess.blueprint = bp
        flag_modified(sess, "blueprint")
    if body.duration_min:
        sess.max_duration_min = body.duration_min
        sess.max_questions = max(3, min(30, round(body.duration_min / 3)))
    if body.window is not None:
        start, end = _window(body.window, now)
        sess.scheduled_at = start
        if end != _aware(sess.invite_expires_at):
            _mint(sess, end, now)
    db.commit()
    db.refresh(sess)
    return _out(db, [sess], with_report=False)[0]


@v1_app.post("/sessions/{session_id}/replace", response_model=SessionOut, status_code=201, tags=["Sessions"])
def replace_session(session_id: str, body: ReplaceIn, response: Response,
                    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key", max_length=128),
                    key: ApiKey = Depends(require_scope("sessions:write")), db: Session = Depends(get_db)):
    """The same person on another round (or the same one again). An open
    call is cancelled and its link dies; a finished call keeps its report.
    Language, voice and length carry over unless given."""
    prior = _idem_lookup(db, key, idempotency_key, body)
    if prior:
        response.status_code = prior.status_code
        return SessionOut.model_validate(prior.body)
    src = _load(db, session_id)
    jd = _jd_by_code(db, body.template)
    cand = db.query(Candidate).filter(Candidate.id == src.candidate_id, Candidate.deleted_at.is_(None)).first()
    if not cand:
        raise HTTPException(410, "The person on this session no longer exists")
    now = datetime.now(timezone.utc)
    if src.status in LIVE:
        src.status = "cancelled"
        src.invite_token_hash = None
        src.ended_at = src.ended_at or now
        src.outcome_reason = f"replaced through the API by a call on {jd.code}"
        db.flush()
    old = src.blueprint or {}
    sess = _create(db, key, cand, jd,
                   language=body.language or old.get("language"),
                   voice=body.voice or old.get("voice"),
                   duration_min=body.duration_min or (src.max_duration_min if src.jd_id == jd.id else None),
                   window=body.window, replaces=src)
    db.commit()
    db.refresh(sess)
    out = _out(db, [sess], with_report=False)[0]
    _idem_store(db, key, idempotency_key, body, 201, out)
    db.commit()
    log.info("api %s: session %s replaces %s", key.name, sess.id, src.id)
    return out


@v1_app.delete("/sessions/{session_id}", status_code=204, tags=["Sessions"])
def cancel_session(session_id: str, key: ApiKey = Depends(require_scope("sessions:write")), db: Session = Depends(get_db)):
    """Cancel an open call; the link stops working at once. A finished call
    cannot be cancelled (409)."""
    sess = _load(db, session_id)
    if sess.status not in LIVE:
        raise HTTPException(409, f"Session is {sess.status} and cannot be cancelled")
    sess.status = "cancelled"
    sess.invite_token_hash = None
    sess.ended_at = sess.ended_at or datetime.now(timezone.utc)
    sess.outcome_reason = "cancelled through the API"
    db.commit()
    return Response(status_code=204)


@v1_app.post("/sessions/{session_id}/join-link", response_model=JoinLinkOut, tags=["Sessions"])
def join_link(session_id: str, key: ApiKey = Depends(require_scope("sessions:write")), db: Session = Depends(get_db)):
    """The person's link, to send through your own channel. Returns the
    current link while it is valid; if it has expired, or a recruiter re-sent
    it from the Acme screen, a fresh link is minted (`renewed`) for the
    usual 7 days and the old one stops working."""
    sess = _load(db, session_id)
    if sess.status not in ("draft", "invited", "in_progress"):
        raise HTTPException(410, f"Session is {sess.status}; there is no call to join")
    url = _join_url(sess)
    if url:
        return JoinLinkOut(join_url=url, expires_at=_aware(sess.invite_expires_at))
    if sess.status == "in_progress":
        raise HTTPException(409, "The call is in progress on its original link")
    now = datetime.now(timezone.utc)
    _mint(sess, now + timedelta(days=get_settings().screener_invite_ttl_days), now)
    db.commit()
    db.refresh(sess)
    return JoinLinkOut(join_url=_join_url(sess), expires_at=_aware(sess.invite_expires_at), renewed=True)


@v1_app.post("/sessions/{session_id}/report-link", response_model=ReportLinkOut, tags=["Reports"])
def report_link(session_id: str, key: ApiKey = Depends(require_scope("reports:read")), db: Session = Depends(get_db)):
    """A short-lived, login-free link to the report page — mint it when the
    user clicks, open it in a new tab, never store it. Each call replaces
    the previous link."""
    sess = _load(db, session_id)
    if sess.status not in FINISHED:
        raise HTTPException(409, f"Session is {sess.status}; the report exists once the call has finished")
    ttl = timedelta(minutes=REPORT_LINK_MINUTES)
    token, token_hash = make_share_token(sess.id, ttl=ttl)
    sess.share_token_hash = token_hash
    db.commit()
    return ReportLinkOut(url=f"{get_settings().frontend_url}/report?token={token}",
                         expires_at=datetime.now(timezone.utc) + ttl)


@v1_app.get("/sessions/{session_id}/report.pdf", tags=["Reports"],
            responses={200: {"content": {"application/pdf": {}}}})
def report_pdf(session_id: str, key: ApiKey = Depends(require_scope("reports:read")), db: Session = Depends(get_db)):
    from app.services.screening_report import render_report_pdf
    sess = _load(db, session_id)
    if sess.status not in FINISHED:
        raise HTTPException(409, f"Session is {sess.status}; the report exists once the call has finished")
    cand = db.get(Candidate, sess.candidate_id)
    name = ((cand.full_name if cand else "caller") or "caller").replace(" ", "-").lower()
    return Response(content=render_report_pdf(db, sess), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="practice-{name}-{sess.id[:8]}.pdf"'})
