"""AI screener — public candidate endpoints (no login).

Access model (mirrors timesheet_email_actions + onboarding invite):
 - Every call carries the invite token; we verify the JWT (audience fence),
   then re-check sha256(token) against the live session row — a resent link
   invalidates old tokens even before they expire.
 - GET verifies and reads; only POSTs mutate (mail scanners prefetch GETs).
 - There is NO text/REST interview path: the conversation happens exclusively
   over the voice WebSocket, so every answered question is covered by camera,
   recording and snapshot checks. Removing the REST loop also closes the
   drive-it-with-curl hole.
 - Rate of damage is bounded by design: the token can only drive ITS OWN
   session forward through the interview flow; it cannot read scores, other
   sessions, or anything else.
"""
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models.candidate import Candidate
from app.models.screening import ScreeningSession, ScreeningTurn, ScreeningMedia
from app.services import s3 as s3svc
from app.services.screening import finalize_session
from app.services.screening_tokens import verify_invite_token, hash_token
import base64

log = logging.getLogger(__name__)

router = APIRouter(prefix="/screen", tags=["AI Screener (public)"])

# --- rate limiting: these endpoints are public (token-gated) — cap per-IP
#     request rates so a leaked link can't be brute-forced or used to hammer
#     the sandbox/vision backends. In-process buckets; good enough for the
#     single-instance deployment, replace with Redis if we scale out. ---
import time as _time

_BUCKETS: dict[str, list] = {}
_RATE_LIMITS = {  # route-class -> (max requests, per seconds)
    "verify": (30, 60), "flag": (60, 60), "snapshot": (30, 60),
    "run-code": (12, 60), "identity": (10, 60), "default": (60, 60),
}


def _rate_limit(request: Request, klass: str) -> None:
    limit, window = _RATE_LIMITS.get(klass, _RATE_LIMITS["default"])
    ip = request.client.host if request.client else "?"
    key = f"{klass}:{ip}"
    now = _time.monotonic()
    hits = [t for t in _BUCKETS.get(key, []) if now - t < window]
    if len(hits) >= limit:
        raise HTTPException(429, "Too many requests — slow down")
    hits.append(now)
    _BUCKETS[key] = hits
    if len(_BUCKETS) > 5000:  # bound memory
        _BUCKETS.clear()


def _duration_guard(sess: ScreeningSession) -> None:
    """Server-side hard stop: the coding round cannot run forever after the
    voice call ended — cap total session wall-clock at max_duration + 40 min."""
    if not sess.started_at:
        return
    started = sess.started_at if sess.started_at.tzinfo else sess.started_at.replace(tzinfo=timezone.utc)
    budget_min = (sess.max_duration_min or 25) + 40
    if (datetime.now(timezone.utc) - started).total_seconds() > budget_min * 60:
        raise HTTPException(410, "The session time budget is over — ask your recruiter to review what was completed")

CONSENT_TEXT_VERSION = "v1"
CONSENT_TEXT = (
    "This screening interview is conducted by an AI assistant on behalf of "
    "Acme Software. Audio and video are recorded and stored securely, and "
    "the transcript is evaluated to produce an advisory report. A human "
    "recruiter reviews every report and makes all hiring decisions. You may "
    "stop the interview at any time. Recordings are retained for a limited "
    "period and then deleted."
)
# A practice call is coaching, not hiring: the notice must not talk about
# recruiters and hiring decisions to a volunteer rehearsing a pitch.
PRACTICE_CONSENT_TEXT_VERSION = "practice-v1"
PRACTICE_CONSENT_TEXT = (
    "This practice call is run by an AI assistant that plays the person you "
    "are calling. Audio and video are recorded and stored securely, and the "
    "transcript is reviewed to produce a coaching report for you and your "
    "coach. It is practice, not an assessment of you as a person, and no "
    "decision about you is made from it. You may stop the call at any time. "
    "Recordings are retained for a limited period and then deleted."
)
def consent_for(sess: ScreeningSession) -> tuple[str, str]:
    """(text, version) of the notice this session's candidate must accept."""
    if ((sess.blueprint or {}).get("mode") or "screening") == "practice":
        return PRACTICE_CONSENT_TEXT, PRACTICE_CONSENT_TEXT_VERSION
    return CONSENT_TEXT, CONSENT_TEXT_VERSION

# media upload limits
_CHUNK_MAX_MB = 25
_ALLOWED_MEDIA = {"video": "video/webm", "audio": "audio/webm", "screenshot": "image/jpeg"}


def _join_open(sess: ScreeningSession) -> bool:
    """Scheduled sessions open 10 minutes before the slot; unscheduled are
    always open (within the invite TTL, which _load_session enforces)."""
    if not sess.scheduled_at or sess.status == "in_progress":
        return True
    at = sess.scheduled_at
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    from datetime import timedelta
    return datetime.now(timezone.utc) >= at - timedelta(minutes=10)


def _load_session(db: Session, token: str) -> ScreeningSession:
    """JWT audience/exp check, then live-row check. 404s are deliberately vague."""
    sid = verify_invite_token(token)
    if not sid:
        raise HTTPException(404, "This link is invalid or has expired")
    sess = db.get(ScreeningSession, sid)
    if (
        not sess or sess.deleted_at
        or not sess.invite_token_hash
        or sess.invite_token_hash != hash_token(token)
    ):
        raise HTTPException(404, "This link is invalid or has expired")
    if sess.invite_expires_at:
        exp = sess.invite_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < datetime.now(timezone.utc):
            raise HTTPException(410, "This invite has expired — ask your recruiter for a new link")
    return sess


class VerifyOut(BaseModel):
    candidate_name: Optional[str]
    role_title: Optional[str]
    status: str
    max_duration_min: Optional[int]
    scheduled_at: Optional[datetime] = None
    can_join: bool = True
    has_reference_photo: bool = False
    identity_status: Optional[str] = None
    accommodations: bool = False
    total_questions: Optional[int] = None
    mode: str = "screening"          # "practice" switches the lobby copy
    consent_text: str
    consent_text_version: str
    already_consented: bool


@router.get("/verify", response_model=VerifyOut)
def verify(request: Request, token: str = Query(...), db: Session = Depends(get_db)):
    """Preflight: lets the UI greet the candidate before anything mutates."""
    _rate_limit(request, "verify")
    sess = _load_session(db, token)
    if sess.status not in ("invited", "in_progress"):
        raise HTTPException(410, f"This interview is no longer available ({sess.status})")
    if not sess.invite_opened_at:
        sess.invite_opened_at = datetime.now(timezone.utc)
        db.commit()
    cand = db.get(Candidate, sess.candidate_id)
    consent_text, consent_version = consent_for(sess)
    return VerifyOut(
        candidate_name=cand.full_name if cand else None,
        role_title=(sess.jd_snapshot or {}).get("title") if sess.jd_snapshot else None,
        status=sess.status,
        max_duration_min=sess.max_duration_min,
        scheduled_at=sess.scheduled_at,
        can_join=_join_open(sess),
        has_reference_photo=(
            db.query(ScreeningMedia)
            .filter_by(session_id=sess.id, kind="reference")
            .filter(ScreeningMedia.deleted_at.is_(None)).count() > 0
        ),
        identity_status=(sess.identity_check or {}).get("status") if sess.identity_check else None,
        accommodations=bool((sess.blueprint or {}).get("accommodations")),
        total_questions=sess.max_questions,
        mode=(sess.blueprint or {}).get("mode") or "screening",
        consent_text=consent_text,
        consent_text_version=consent_version,
        already_consented=sess.consent_given_at is not None,
    )


class ConsentIn(BaseModel):
    token: str
    consent_text_version: str


@router.post("/consent")
def give_consent(body: ConsentIn, request: Request, db: Session = Depends(get_db)):
    sess = _load_session(db, body.token)
    if sess.status not in ("invited", "in_progress"):
        raise HTTPException(410, "This interview is no longer available")
    if body.consent_text_version != consent_for(sess)[1]:
        raise HTTPException(400, "Consent text out of date — reload the page")
    if not sess.consent_given_at:
        sess.consent_given_at = datetime.now(timezone.utc)
        sess.consent_text_version = body.consent_text_version
        sess.consent_ip = request.client.host if request.client else None
        db.commit()
    return {"ok": True}


class TokenIn(BaseModel):
    token: str


class MediaPresignIn(BaseModel):
    token: str
    kind: str
    chunk_seq: int = Field(ge=0, le=2000)
    offset_sec: Optional[float] = None


@router.post("/media/presign")
def presign_media_chunk(body: MediaPresignIn, db: Session = Depends(get_db)):
    """Browser uploads recording chunks straight to S3 during the interview.
    Key is server-chosen; the client never supplies s3 paths."""
    sess = _load_session(db, body.token)
    if sess.status != "in_progress":
        raise HTTPException(410, "Interview is not in progress")
    content_type = _ALLOWED_MEDIA.get(body.kind)
    if not content_type:
        raise HTTPException(400, f"kind must be one of {sorted(_ALLOWED_MEDIA)}")

    existing = (
        db.query(ScreeningMedia)
        .filter_by(session_id=sess.id, kind=body.kind, chunk_seq=body.chunk_seq)
        .first()
    )
    if existing:
        media = existing
    else:
        settings = get_settings()
        from datetime import timedelta
        media = ScreeningMedia(
            session_id=sess.id, kind=body.kind, chunk_seq=body.chunk_seq,
            s3_key=f"screenings/{sess.id}/{body.kind}-{body.chunk_seq:05d}.webm",
            content_type=content_type,
            offset_sec=body.offset_sec,
            expires_at=datetime.now(timezone.utc)
                        + timedelta(days=settings.screener_media_retention_days),
        )
        db.add(media)
        db.commit()

    presigned = s3svc.presign_put(media.s3_key, content_type, expires=600)
    return {"chunk_id": media.id, "upload_url": presigned["upload_url"],
            "headers": presigned.get("headers", {})}


# --------------------------------------------------------------------------
# identity + integrity capture
# --------------------------------------------------------------------------

_IMG_MAX_B64 = 700_000  # ~500 KB of JPEG


def _decode_image(image_b64: str) -> bytes:
    if len(image_b64) > _IMG_MAX_B64:
        raise HTTPException(400, "Image too large")
    try:
        raw = base64.b64decode(image_b64.split(",")[-1], validate=True)
    except Exception:
        raise HTTPException(400, "Invalid image data")
    if not raw.startswith(b"\xff\xd8"):
        raise HTTPException(400, "Only JPEG frames are accepted")
    return raw


def _store_frame(db: Session, sess: ScreeningSession, kind: str, raw: bytes) -> ScreeningMedia:
    """Persist one proctoring frame.

    The sequence number used to be `count()`, which two concurrent snapshots
    read identically — the second insert then tripped
    screening_media_chunk_uniq, 500'd, and the frame (plus its vision verdict)
    was lost. Take max+1 and retry on collision instead: a dropped frame is a
    blind spot in proctoring, so this path must not fail on a race.
    """
    from datetime import timedelta
    from sqlalchemy import func as _f
    from app.config import get_settings as _gs
    exp = (datetime.now(timezone.utc)
           + timedelta(days=_gs().screener_media_retention_days))
    seq = -1
    for attempt in range(8):
        if seq < 0 or attempt:
            # Re-read the high-water mark on every retry. Guessing seq+1 from a
            # stale read just collides again when several writers are queued.
            top = (db.query(_f.max(ScreeningMedia.chunk_seq))
                   .filter_by(session_id=sess.id, kind=kind).scalar())
            seq = 0 if top is None else int(top) + 1
        m = ScreeningMedia(
            session_id=sess.id, kind=kind, chunk_seq=seq,
            s3_key=f"screenings/{sess.id}/{kind}-{seq:04d}.jpg",
            content_type="image/jpeg", size_bytes=len(raw),
            expires_at=exp,
        )
        sp = db.begin_nested()
        try:
            db.add(m)
            db.flush()
            sp.commit()
        except IntegrityError:
            sp.rollback()
            continue
        s3svc.put_object_bytes(m.s3_key, raw, "image/jpeg")
        return m
    raise HTTPException(503, "Could not store frame, please retry")


class IdentityIn(BaseModel):
    token: str
    image_b64: str


@router.post("/identity")
def identity_check(body: IdentityIn, request: Request, db: Session = Depends(get_db)):
    """Lobby selfie. Compared against the recruiter's reference photo when one
    exists; always stored as the baseline for mid-interview frame checks.
    Never blocks the interview — a mismatch is recorded and disclosed."""
    from app.services import screening_vision
    _rate_limit(request, "identity")
    sess = _load_session(db, body.token)
    if sess.status not in ("invited", "in_progress"):
        raise HTTPException(410, "This interview is no longer available")
    raw = _decode_image(body.image_b64)
    selfie = _store_frame(db, sess, "selfie", raw)

    ref = (
        db.query(ScreeningMedia)
        .filter_by(session_id=sess.id, kind="reference")
        .filter(ScreeningMedia.deleted_at.is_(None)).first()
    )
    result: dict
    if ref is None:
        # The check-in photo IS the identity reference: every mid-interview frame
        # is compared against it (person_swap / multi_person). A recruiter-
        # supplied photo only adds a lobby comparison; the form no longer asks
        # for one (Satish 2026-09-16).
        result = {"status": "no_reference", "confidence": None, "people_count": None,
                  "notes": "Check-in photo taken; every frame during the interview is checked against it."}
    else:
        try:
            v = screening_vision.compare_faces(s3svc.get_object_bytes(ref.s3_key), raw)
            sess.prompt_tokens = (sess.prompt_tokens or 0) + v.get("prompt_tokens", 0)
            sess.completion_tokens = (sess.completion_tokens or 0) + v.get("completion_tokens", 0)
            if v["same_person"] is True:
                status = "verified"
            elif v["same_person"] is False:
                status = "mismatch"
            else:
                status = "no_face"
            result = {"status": status, "confidence": v["confidence"],
                      "people_count": v["people_count"], "notes": v["notes"]}
        except Exception:
            log.exception("identity compare failed for %s", sess.id)
            result = {"status": "error", "confidence": None, "people_count": None,
                      "notes": "Verification service unavailable; selfie stored."}
    result["checked_at"] = datetime.now(timezone.utc).isoformat()
    result["selfie_media_id"] = selfie.id
    sess.identity_check = result
    if result["status"] == "mismatch":
        sess.integrity_flags = list(sess.integrity_flags or []) + [{
            "flag": "identity_mismatch", "turn": None, "media_id": selfie.id,
            "at": result["checked_at"],
        }]
    db.commit()
    return {"status": result["status"], "confidence": result.get("confidence")}


class SnapshotIn(BaseModel):
    token: str
    image_b64: str
    reason: str = "periodic"   # periodic | tab_blur | manual


@router.post("/snapshot")
def snapshot(body: SnapshotIn, request: Request, db: Session = Depends(get_db)):
    """Mid-interview webcam frame. Stored as proof; compared against the lobby
    selfie for person-swap / extra people. Capped per session."""
    from app.services import screening_vision
    from sqlalchemy.orm.attributes import flag_modified
    _rate_limit(request, "snapshot")
    sess = _load_session(db, body.token)
    if (sess.blueprint or {}).get("mode") == "practice":
        # A practice call is not proctored: callers read their notes, look at
        # their script, sit anywhere. No vision scan, no gaze flags, no cost.
        return {"ok": True, "flags": []}
    if sess.status != "in_progress":
        raise HTTPException(410, "Interview is not in progress")
    n = db.query(ScreeningMedia).filter_by(session_id=sess.id, kind="snapshot").count()
    if n >= 40:
        return {"ok": True, "flags": []}
    raw = _decode_image(body.image_b64)
    snap = _store_frame(db, sess, "snapshot", raw)
    if sess.started_at:
        st = sess.started_at if sess.started_at.tzinfo else sess.started_at.replace(tzinfo=timezone.utc)
        snap.offset_sec = (datetime.now(timezone.utc) - st).total_seconds()

    flags: list[str] = []
    selfie = (
        db.query(ScreeningMedia)
        .filter_by(session_id=sess.id, kind="selfie")
        .filter(ScreeningMedia.deleted_at.is_(None))
        .order_by(ScreeningMedia.chunk_seq).first()
    )
    if selfie is not None:
        try:
            v = screening_vision.scan_frame(s3svc.get_object_bytes(selfie.s3_key), raw)
            sess.prompt_tokens = (sess.prompt_tokens or 0) + v.get("prompt_tokens", 0)
            sess.completion_tokens = (sess.completion_tokens or 0) + v.get("completion_tokens", 0)
            if v["people_count"] and v["people_count"] > 1:
                flags.append("multi_person")
            if v["people_count"] == 0:
                flags.append("no_face")
            elif v["same_person"] is False:
                # only meaningful when someone is actually visible
                flags.append("person_swap")
            # these existed in the vision result all along but were never
            # mapped to flags — gaze/phone/obscured could not fire before
            if v.get("looking_away"):
                flags.append("gaze_away")
            if v.get("phone_visible"):
                flags.append("phone_detected")
            if v.get("face_obscured"):
                flags.append("face_obscured")
        except Exception:
            log.exception("snapshot scan failed for %s", sess.id)
    now = datetime.now(timezone.utc).isoformat()
    if flags:
        sess.integrity_flags = list(sess.integrity_flags or []) + [
            {"flag": f, "turn": None, "media_id": snap.id, "at": now} for f in flags
        ]
    # coverage counters — proof the session was actually watched
    pr = dict(sess.proctor or {})
    pr["snapshots_analyzed"] = pr.get("snapshots_analyzed", 0) + 1
    pr["frames_flagged"] = pr.get("frames_flagged", 0) + (1 if flags else 0)
    pr["last_check_at"] = now
    sess.proctor = pr
    flag_modified(sess, "proctor")
    db.commit()
    return {"ok": True, "flags": flags,
            "checks": pr["snapshots_analyzed"], "anomalies": pr["frames_flagged"]}


# --------------------------------------------------------------------------
# tab-switch enforcement + coding exercise
# --------------------------------------------------------------------------

# Client-observed integrity events. (Deleted by accident with the text-mode
# removal — /screen/flag then 500'd with NameError, which is why tab switches
# went undetected during the coding round.)
_ALLOWED_CLIENT_FLAGS = {
    "tab_blur", "paste", "fullscreen_exit", "multi_face", "no_face",
    "typing", "keyboard_sounds", "background_voice", "second_display",
}
# server-derived (vision) flags: gaze_away, phone_detected, person_swap, multi_person

TAB_SWITCH_LIMIT = 5  # the 6th switch ends the interview


def _tab_switch_count(sess: ScreeningSession) -> int:
    return sum(
        1 for f in (sess.integrity_flags or [])
        if (f.get("flag") if isinstance(f, dict) else f) == "tab_blur"
    )


def _terminate_for_cheating(db: Session, sess: ScreeningSession, reason: str) -> None:
    """Hard stop: record why, kill the link, score whatever exists so the
    recruiter still gets a report with the evidence."""
    from app.services.screening import finalize_session
    sess.integrity_flags = list(sess.integrity_flags or []) + [{
        "flag": "auto_terminated", "turn": None, "media_id": None,
        "at": datetime.now(timezone.utc).isoformat(),
    }]
    finalize_session(db, sess)
    # the termination reason must survive whatever finalize wrote
    extra = sess.outcome_reason if sess.outcome_reason and sess.outcome_reason != reason else None
    sess.outcome_reason = reason + (f" ({extra})" if extra else "")
    sess.summary = f"[INTERVIEW AUTO-TERMINATED: {reason}]\n\n" + (sess.summary or "")
    sess.invite_token_hash = None


class FlagIn(BaseModel):
    token: str
    name: str


@router.post("/flag")
def report_flag(body: FlagIn, request: Request, db: Session = Depends(get_db)):
    """Client-observed integrity event (text/coding stages; the voice stage
    sends these over the WebSocket). Counts tab switches and enforces the
    limit: warn up to 5, terminate on the 6th."""
    _rate_limit(request, "flag")
    sess = _load_session(db, body.token)
    if sess.status != "in_progress":
        raise HTTPException(410, "Interview is not in progress")
    if body.name not in _ALLOWED_CLIENT_FLAGS:
        raise HTTPException(400, "Unknown flag")
    if body.name == "second_display":
        from sqlalchemy.orm.attributes import flag_modified
        pr = dict(sess.proctor or {})
        pr["second_display"] = True
        sess.proctor = pr
        flag_modified(sess, "proctor")
    sess.integrity_flags = list(sess.integrity_flags or []) + [{
        "flag": body.name, "turn": None, "media_id": None,
        "at": datetime.now(timezone.utc).isoformat(),
    }]
    switches = _tab_switch_count(sess)
    if body.name == "tab_blur" and switches > TAB_SWITCH_LIMIT:
        _terminate_for_cheating(
            db, sess,
            f"Ended automatically: {switches} tab switches (limit {TAB_SWITCH_LIMIT}). "
            "The candidate was warned on each switch.",
        )
        db.commit()
        return {"ok": True, "terminated": True,
                "message": "The interview has ended: you switched away too many times."}
    db.commit()
    remaining = max(0, TAB_SWITCH_LIMIT - switches) if body.name == "tab_blur" else None
    return {"ok": True, "terminated": False, "tab_switches": switches,
            "warnings_left": remaining}


def _challenges_of(sess: ScreeningSession) -> list:
    """Blueprint may carry coding_challenges[] (new) or coding_challenge (old).
    The round only runs when the recruiter switched it on (coding_enabled)."""
    if not (sess.blueprint or {}).get("coding_enabled"):
        return []
    bp = sess.blueprint or {}
    ch = bp.get("coding_challenges")
    if ch:
        return ch
    legacy = bp.get("coding_challenge")
    return [legacy] if legacy else []


def _coding_state(sess: ScreeningSession) -> dict:
    c = dict(sess.coding or {})
    if "challenges" not in c:
        c["challenges"] = [
            {"challenge": meta, "runs": []} for meta in _challenges_of(sess)
        ]
        c["current_index"] = 0
    return c


def _current_challenge(c: dict) -> dict | None:
    i = c.get("current_index", 0)
    chs = c.get("challenges") or []
    return chs[i] if i < len(chs) else None


@router.post("/coding")
def get_coding_challenge(body: TokenIn, db: Session = Depends(get_db)):
    """Reveal the current coding exercise (1 of up to 3). Marks its start time
    for the too-quick heuristic."""
    from sqlalchemy.orm.attributes import flag_modified
    sess = _load_session(db, body.token)
    if sess.status != "in_progress":
        raise HTTPException(410, "Interview is not in progress")
    if not _challenges_of(sess):
        raise HTTPException(404, "No coding exercise for this interview")
    coding = _coding_state(sess)
    cur = _current_challenge(coding)
    if cur is None:
        raise HTTPException(409, "All exercises already submitted")
    if not cur.get("started_at"):
        cur["started_at"] = datetime.now(timezone.utc).isoformat()
    sess.coding = coding
    flag_modified(sess, "coding")
    db.commit()
    meta = cur["challenge"]
    return {
        "index": coding["current_index"],
        "total": len(coding["challenges"]),
        "prompt": meta["prompt"],
        "languages": meta.get("languages") or ["python"],
        "kind": meta.get("kind"),
        "difficulty": meta.get("difficulty"),
        "starter_code": meta.get("starter_code") or "",
        "sample_tests": [t.get("name", "check") for t in (meta.get("sample_tests") or [])],
        "hint_available": False,
    }


class RunCodeIn(BaseModel):
    token: str
    language: str
    code: str = Field(min_length=1, max_length=20000)


@router.post("/run-code")
def run_candidate_code(body: RunCodeIn, request: Request, db: Session = Depends(get_db)):
    """Execute in the sandbox; every run is recorded against the current
    exercise (a reviewer can replay the iteration path)."""
    from sqlalchemy.orm.attributes import flag_modified
    from app.services.code_runner import run_code, LANGS
    _rate_limit(request, "run-code")
    sess = _load_session(db, body.token)
    if sess.status != "in_progress":
        raise HTTPException(410, "Interview is not in progress")
    _duration_guard(sess)
    coding = _coding_state(sess)
    cur = _current_challenge(coding)
    if cur is None or not cur.get("started_at"):
        raise HTTPException(400, "Coding exercise not started")
    if body.language not in (cur["challenge"].get("languages") or list(LANGS)):
        raise HTTPException(400, "Language not offered for this exercise")
    runs = cur.get("runs") or []
    if len(runs) >= 15:
        raise HTTPException(429, "Run limit reached — submit your best attempt")
    try:
        result = run_code(body.language, body.code)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    runs.append({
        "language": body.language,
        "code_len": len(body.code),
        "stdout": result["stdout"], "stderr": result["stderr"],
        "exit_code": result["exit_code"], "duration_ms": result["duration_ms"],
        "timed_out": result["timed_out"],
        "at": datetime.now(timezone.utc).isoformat(),
    })
    cur["runs"] = runs
    sess.coding = coding
    flag_modified(sess, "coding")
    db.commit()
    # sample-test verdicts: stdout-substring checks, language-agnostic
    tests = []
    for t in (cur["challenge"].get("sample_tests") or []):
        expected = str(t.get("expected_stdout_contains", ""))
        tests.append({
            "name": t.get("name", "check"),
            "passed": bool(expected) and expected in (result["stdout"] or ""),
        })
    return {**result, "tests": tests}


class CodingTelemetry(BaseModel):
    keystrokes: int = 0
    paste_events: int = 0
    pasted_chars: int = 0
    time_spent_sec: int = 0
    tab_switches: int = 0


class SubmitCodeIn(BaseModel):
    token: str
    language: str
    code: str = Field(min_length=1, max_length=20000)
    telemetry: CodingTelemetry
    skip: bool = False   # candidate explicitly skipped this exercise


@router.post("/coding/submit")
def submit_code(body: SubmitCodeIn, background: BackgroundTasks, db: Session = Depends(get_db)):
    """Submit the current exercise: deterministic cheat verdict from telemetry,
    then either advance to the next exercise or score the whole session."""
    from sqlalchemy.orm.attributes import flag_modified
    sess = _load_session(db, body.token)
    if sess.status != "in_progress":
        raise HTTPException(410, "Interview is not in progress")
    coding = _coding_state(sess)
    cur = _current_challenge(coding)
    if cur is None or not cur.get("started_at"):
        raise HTTPException(400, "Coding exercise not started")

    tel = body.telemetry
    # Did they actually attempt it? Starter code handed back unchanged (or a
    # handful of characters) is NOT a submission — it scores 0, deterministically,
    # and is labelled as such. (2026-09-03: three untouched submits scored 7/10.)
    starter = ((cur.get("challenge") or {}).get("starter_code") or "")
    norm = lambda t: "".join((t or "").split())
    delta = len(norm(body.code)) - len(norm(starter))
    runs = cur.get("runs") or []
    attempted = (not body.skip) and (norm(body.code) != norm(starter)) and (delta >= 25 or bool(runs))
    last_run = runs[-1] if runs else {}
    tests = last_run.get("tests") or []
    reasons: list[str] = []
    if tel.pasted_chars > 80 and tel.pasted_chars > 0.4 * max(1, len(body.code)):
        reasons.append(f"{tel.pasted_chars} characters pasted (code is {len(body.code)} chars)")
    if tel.keystrokes < 0.3 * len(body.code) and tel.pasted_chars > 0:
        reasons.append(f"only {tel.keystrokes} keystrokes for {len(body.code)} chars of code")
    if tel.time_spent_sec < 45 and len(body.code) > 200:
        reasons.append(f"submitted in {tel.time_spent_sec}s — implausibly quick")
    if tel.tab_switches >= 2:
        reasons.append(f"{tel.tab_switches} tab switches during the exercise")
    suspicion = "flagged" if reasons else ("suspect" if tel.paste_events else "clean")

    cur.update({
        "language": body.language,
        "code": body.code,
        "telemetry": tel.model_dump(),
        "verdict": ({"suspicion": "clean", "reasons": []} if not attempted
                    else {"suspicion": suspicion, "reasons": reasons}),
        "attempted": attempted,
        "skipped": bool(body.skip),
        "tests_passed": sum(1 for t in tests if t.get("passed")) if attempted else 0,
        "tests_total": len(tests),
        "submitted_at": datetime.now(timezone.utc).isoformat(),
    })
    if attempted and suspicion == "flagged":
        sess.integrity_flags = list(sess.integrity_flags or []) + [{
            "flag": "code_pasted" if tel.pasted_chars else "too_quick",
            "turn": None, "media_id": None,
            "at": datetime.now(timezone.utc).isoformat(),
        }]

    coding["current_index"] = coding.get("current_index", 0) + 1
    sess.coding = coding
    flag_modified(sess, "coding")

    nxt = _current_challenge(coding)
    if nxt is not None:
        db.commit()
        meta = nxt["challenge"]
        nxt["started_at"] = datetime.now(timezone.utc).isoformat()
        sess.coding = coding
        flag_modified(sess, "coding")
        db.commit()
        return {
            "done": False,
            "next": {
                "index": coding["current_index"], "total": len(coding["challenges"]),
                "prompt": meta["prompt"], "languages": meta.get("languages") or ["python"],
                "kind": meta.get("kind"), "difficulty": meta.get("difficulty"),
                "starter_code": meta.get("starter_code") or "",
                "sample_tests": [t.get("name", "check") for t in (meta.get("sample_tests") or [])],
                "hint_available": False,
            },
        }

    # Last exercise: persist, answer the candidate IMMEDIATELY, and score in
    # the background. Finalize is two LLM passes + video stitching (~1 min);
    # doing it inline held the response past the proxy timeout — the candidate
    # saw a spinner that never resolved (2026-09-02).
    db.commit()
    from app.routers.screening_live import _finalize_bg
    background.add_task(_finalize_bg, sess.id)
    return {
        "done": True,
        "closing_message": "That's everything — thank you! The team will review your interview and code and get back to you.",
    }

# --------------------------------------------------------------------------
# shared view-only report
# --------------------------------------------------------------------------

@router.get("/report-data")
def shared_report_data(token: str = Query(...), db: Session = Depends(get_db)):
    """Read-only report for a share-link holder (hiring managers without a
    login). Token is audience-fenced + hash-checked against the live row, so
    revoking or re-minting kills old links instantly."""
    from app.services.screening_tokens import verify_share_token, hash_token as _hash
    from app.models.jd import JobDescription
    sid = verify_share_token(token)
    if not sid:
        raise HTTPException(404, "This report link is invalid or has expired")
    sess = db.get(ScreeningSession, sid)
    if (
        not sess or sess.deleted_at
        or not sess.share_token_hash
        or sess.share_token_hash != _hash(token)
    ):
        raise HTTPException(404, "This report link is invalid or has expired")

    cand = db.get(Candidate, sess.candidate_id)
    jd = db.get(JobDescription, sess.jd_id) if sess.jd_id else None
    turns = (
        db.query(ScreeningTurn)
        .filter_by(session_id=sess.id).order_by(ScreeningTurn.seq).all()
    )
    media = (
        db.query(ScreeningMedia)
        .filter_by(session_id=sess.id)
        .filter(ScreeningMedia.deleted_at.is_(None)).all()
    )
    # CLIENT EDITION (Satish 2026-09-16): the share-link reader is a hiring
    # manager at the client. They get the verdict, requirement coverage,
    # strengths/concerns/probes, communication in words, ONE integrity
    # sentence, the recording and the transcript. No rubric, no raw signal
    # names or penalties, no internal notes, no per-answer scores.
    rep = sess.report or {}
    fit = rep.get("jd_fit") or None
    comm = (rep.get("communication") or {}).get("assessment") or None
    integ = rep.get("integrity") or {}
    return {
        "candidate_name": cand.full_name if cand else None,
        "role_title": (sess.jd_snapshot or {}).get("title") or (jd.title if jd else None),
        "status": sess.status,
        # Practice calls: the coaching sheet (readiness, fixes, objections,
        # rounds) so the share page can render a coaching report, not a
        # hiring one. None for screenings.
        "mode": rep.get("mode") or "screening",
        "coaching": rep.get("coaching") if rep.get("mode") == "practice" else None,
        "attempt_no": sess.attempt_no,
        "language": (sess.blueprint or {}).get("language"),
        "started_at": sess.started_at,
        "duration_sec": sess.duration_sec,
        "overall_score": sess.overall_score,
        "recommendation": sess.recommendation,
        "summary": sess.summary,
        "report": {
            "verdict": rep.get("verdict"),
            "strengths": rep.get("strengths") or [],
            "concerns": rep.get("concerns") or [],
            "next_round_probes": rep.get("next_round_probes") or [],
            "competencies": [
                {"key": c.get("key"), "score": c.get("score"), "level_observed": c.get("level_observed"),
                 "anchors_met": (c.get("anchors_met") or [])[:2], "anchors_missed": (c.get("anchors_missed") or [])[:2]}
                for c in (rep.get("competencies") or [])
            ],
            "communication": {"level": comm.get("level"), "summary": comm.get("summary"),
                              "flags": (comm.get("flags") or [])[:3]} if comm else None,
            "integrity": {"score": integ.get("score"), "sentence": _integrity_sentence(sess, integ)},
            "jd_fit": {
                "score": fit.get("score"), "summary": fit.get("summary"), "coverage": fit.get("coverage"),
                "coverage_pct": fit.get("coverage_pct"),
                "requirements": [
                    {"key": q.get("key"), "requirement": q.get("requirement"), "importance": q.get("importance"),
                     "status": q.get("status"), "reasoning": q.get("reasoning")}
                    for q in (fit.get("requirements") or [])
                ],
                "missed_questions": [
                    {"requirement": m.get("requirement"), "why_it_matters": m.get("why_it_matters"),
                     "suggested_question": m.get("suggested_question")}
                    for m in (fit.get("missed_questions") or [])
                ],
            } if fit else None,
        } if rep else None,
        "turns": [
            {"seq": t.seq, "kind": t.kind, "topic_key": t.topic_key,
             "question_text": t.question_text, "answer_text": t.answer_text,
             "audio_start_sec": t.audio_start_sec}
            for t in turns if t.kind in ("question", "probe") or t.question_text
        ],
        "media": [
            {"id": m.id, "kind": m.kind, "chunk_seq": m.chunk_seq,
             "url": s3svc.presign_get_asset(m.s3_key, expires=3600)}
            for m in media if m.kind in ("video_full", "video")
        ],
    }


_SIGNAL_WORDS = {
    "gaze_away": "looked away from the screen", "keyboard_sounds": "typing was heard",
    "multi_person": "someone else appeared in frame", "tab_blur": "switched browser tabs",
    "fullscreen_exit": "left full screen", "paste": "pasted text", "code_pasted": "pasted code",
    "typing": "typed during answers", "phone_detected": "a phone was visible", "face_obscured": "the face was covered",
    "no_face": "the face left the frame", "person_swap": "a different person appeared",
    "identity_mismatch": "the check-in photo did not match", "too_quick": "answered unusually fast",
}


def _integrity_sentence(sess: ScreeningSession, integ: dict) -> str:
    """One plain sentence for a client reader — no signal names, no penalties."""
    score = integ.get("score")
    counts: dict[str, int] = {}
    for f in (sess.integrity_flags or []):
        if isinstance(f, dict) and f.get("flag") and f["flag"] != "compliance_review":
            counts[f["flag"]] = counts.get(f["flag"], 0) + 1
    serious = [k for k in ("person_swap", "identity_mismatch", "multi_person", "paste", "code_pasted", "phone_detected") if counts.get(k)]
    if score is None:
        return "Integrity checks were not available for this interview."
    head = ("No serious integrity concerns." if score >= 70
            else "Some integrity concerns worth a look." if score >= 40
            else "Serious integrity concerns — please review the recording.")
    idc = (sess.identity_check or {}).get("status")
    ident = ("The person on camera matched the photo on file." if idc == "verified"
             else "The photo on file did not match the person on camera." if idc == "mismatch"
             else "The same person was on camera throughout." if not counts.get("person_swap") and (sess.proctor or {}).get("snapshots_analyzed")
             else "")
    notes = []
    for k in serious[:2]:
        notes.append(f"{_SIGNAL_WORDS[k]} ({counts[k]}×)")
    if not serious and counts.get("gaze_away", 0) >= 20:
        notes.append("the candidate glanced away from the screen often")
    tail = (" Noted: " + "; ".join(notes) + ".") if notes else ""
    return " ".join(x for x in (head, ident) if x) + tail


# --------------------------------------------------------------------------
# coding hint, exit survey, accommodations text path
# --------------------------------------------------------------------------

class HintIn(BaseModel):
    token: str
    code: str = Field(default="", max_length=20000)


@router.post("/coding/hint")
def coding_hint(body: HintIn, request: Request, db: Session = Depends(get_db)):
    """One hint per exercise, generated against the candidate's actual code.
    Usage is recorded and disclosed in the report — HOW someone uses help is
    signal, not shame."""
    from sqlalchemy.orm.attributes import flag_modified
    from app.services.resume_analyser import _call_llm
    _rate_limit(request, "run-code")
    sess = _load_session(db, body.token)
    if sess.status != "in_progress":
        raise HTTPException(410, "Interview is not in progress")
    coding = _coding_state(sess)
    cur = _current_challenge(coding)
    if cur is None or not cur.get("started_at"):
        raise HTTPException(400, "Coding exercise not started")
    # Hints are disabled: an interviewer doesn't hand out solutions, and a hint
    # made every submission look partly assisted.
    raise HTTPException(410, "Hints are not available in this interview")
    if cur.get("hint"):  # pragma: no cover — unreachable, kept for history
        return {"hint": cur["hint"], "already_used": True}
    r = _call_llm(
        system=("You give ONE compact coding hint (2-3 sentences). Point at the idea or"
                " the bug, never write the solution code. JSON only."),
        user=(f"Task: {cur['challenge'].get('prompt')}\n\nCandidate's current code"
              f" (may be empty):\n{body.code[:4000]}\n\nReturn their next nudge."),
        model="", schema={"type": "object", "properties": {"hint": {"type": "string"}},
                          "required": ["hint"]},
    )
    hint = str(r["parsed"].get("hint", ""))[:500]
    sess.prompt_tokens = (sess.prompt_tokens or 0) + (r.get("prompt_tokens") or 0)
    sess.completion_tokens = (sess.completion_tokens or 0) + (r.get("completion_tokens") or 0)
    cur["hint"] = hint
    cur["hint_at"] = datetime.now(timezone.utc).isoformat()
    sess.coding = coding
    flag_modified(sess, "coding")
    db.commit()
    return {"hint": hint, "already_used": False}


class SurveyIn(BaseModel):
    token: str
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=1000)


@router.post("/survey")
def exit_survey(body: SurveyIn, db: Session = Depends(get_db)):
    """Candidate NPS on the screening experience itself. One shot."""
    from sqlalchemy.orm.attributes import flag_modified
    sess = _load_session(db, body.token)
    if sess.status not in ("completed", "inconclusive", "abandoned"):
        raise HTTPException(400, "The interview hasn't finished yet")
    if sess.candidate_feedback:
        return {"ok": True}
    sess.candidate_feedback = {
        "rating": body.rating,
        "comment": body.comment.strip()[:1000],
        "submitted_at": datetime.now(timezone.utc).isoformat(),
    }
    flag_modified(sess, "candidate_feedback")
    db.commit()
    return {"ok": True}


# --- accommodations: a recruiter-approved text path for candidates who cannot
#     use voice. Gated per-session (blueprint.accommodations) — this is a
#     documented accessibility accommodation, not a general fallback, and the
#     report records that the session ran in text mode. ---

def _require_accommodations(sess: ScreeningSession) -> None:
    if not (sess.blueprint or {}).get("accommodations"):
        raise HTTPException(403, "This interview runs over voice")


class AccStartIn(BaseModel):
    token: str


@router.post("/text/start")
def accommodations_start(body: AccStartIn, db: Session = Depends(get_db)):
    from app.services.screening import open_interview
    sess = _load_session(db, body.token)
    _require_accommodations(sess)
    if not sess.consent_given_at:
        raise HTTPException(400, "Consent required before starting")
    if not _join_open(sess):
        raise HTTPException(425, "The interview hasn't opened yet")
    if sess.status == "invited":
        sess.status = "in_progress"
        sess.started_at = datetime.now(timezone.utc)
        sess.integrity_flags = list(sess.integrity_flags or []) + [{
            "flag": "accommodations_text_mode", "turn": None, "media_id": None,
            "at": datetime.now(timezone.utc).isoformat()}]
        turn = open_interview(db, sess)
        db.commit()
    elif sess.status == "in_progress":
        turn = (db.query(ScreeningTurn).filter_by(session_id=sess.id)
                .order_by(ScreeningTurn.seq.desc()).first())
        if turn is None or turn.answer_text is not None:
            raise HTTPException(409, "Interview is mid-transition; retry in a moment")
    else:
        raise HTTPException(410, f"This interview is no longer available ({sess.status})")
    return {"turn": {"seq": turn.seq, "question_text": turn.question_text or ""}}


class AccAnswerIn(BaseModel):
    token: str
    seq: int
    answer_text: str = Field(min_length=1, max_length=8000)


@router.post("/text/answer")
def accommodations_answer(body: AccAnswerIn, db: Session = Depends(get_db)):
    from app.services.screening import submit_answer_and_advance, finalize_session
    sess = _load_session(db, body.token)
    _require_accommodations(sess)
    if sess.status != "in_progress":
        raise HTTPException(410, "Interview is not in progress")
    current = (db.query(ScreeningTurn).filter_by(session_id=sess.id)
               .order_by(ScreeningTurn.seq.desc()).first())
    if not current or current.seq != body.seq:
        raise HTTPException(409, "Out-of-order answer; refresh the question")
    if current.answer_text is not None:
        raise HTTPException(409, "This question was already answered")
    try:
        _, next_turn = submit_answer_and_advance(db, sess, body.answer_text)
    except ValueError as e:
        raise HTTPException(409, str(e))
    if next_turn is None:
        coding_pending = bool(
            _challenges_of(sess) and not all(
                ch.get("submitted_at") for ch in (_coding_state(sess).get("challenges") or [])))
        if coding_pending:
            db.commit()
            return {"done": True, "coding_pending": True,
                    "closing_message": "One last step — a short coding exercise."}
        finalize_session(db, sess)
        db.commit()
        return {"done": True, "coding_pending": False,
                "closing_message": "That's everything — thank you. The team will review and be in touch."}
    db.commit()
    return {"done": False,
            "turn": {"seq": next_turn.seq, "question_text": next_turn.question_text or ""}}
