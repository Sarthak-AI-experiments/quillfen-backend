"""Shareable practice links — the no-email door onto a practice call.

Two routers in one file because they are two ends of the same door:

  /practice-links  (admin, login)   create / list / switch a link on or off
  /practice        (public, no login)   read a link, join through it

Why (2026-11-19): a batch of 21 invite emails to Gmail was accepted by SES,
bounced nowhere, and still most of the callers "never got a mail". The admin
now circulates ONE link on WhatsApp; the caller types name + phone (+
organisation, + email if they have one) and lands in the lobby. Every join is
an ordinary practice session — same engine, list, report and verdict — so
nothing downstream changes.

Safety: a link is unguessable (71-bit slug), can be switched off, dated and
capped; joins are rate-limited per IP; the honeypot field rejects bots. A
join cannot read anything — it only mints a session for the person joining.
A second join with the same phone while their session is still open gives
them THAT session's link back (a dropped tab, a refresh), not a new session.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.config import get_settings
from app.database import get_db
from app.models.candidate import Candidate
from app.models.jd import JobDescription
from app.models.practice_link import PracticeLink, make_slug
from app.models.screening import ScreeningSession
from app.models.user import User
from app.routers.careers import _EMAIL_RE, client_ip
from app.routers.screening_public import _rate_limit
from app.services.candidate_duplicates import normalize_phone
from app.services.screening import generate_blueprint
from app.services.screening_tokens import make_invite_token

log = logging.getLogger(__name__)

admin_router = APIRouter(prefix="/practice-links", tags=["Call Practice"])
public_router = APIRouter(prefix="/practice", tags=["Call Practice (public)"])

SOURCE = "practice_link"
# A self-started session's token lives a short while: the person is joining
# NOW, and a dead link on a shared phone is a smaller hole than a week-long one.
JOIN_TOKEN_TTL_HOURS = 24
LANGUAGES = {"Hindi", "Hinglish", "English"}
VOICES = {"arjun", "kiara", "matthew", "tiffany", "amy"}


def _aware(d: Optional[datetime]) -> Optional[datetime]:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def link_url(link: PracticeLink) -> str:
    return f"{get_settings().frontend_url}/practice/join?l={link.slug}"


def _uses(db: Session, link_ids: list[str]) -> dict[str, int]:
    if not link_ids:
        return {}
    rows = (
        db.query(ScreeningSession.practice_link_id, func.count())
        .filter(ScreeningSession.practice_link_id.in_(link_ids), ScreeningSession.deleted_at.is_(None))
        .group_by(ScreeningSession.practice_link_id).all()
    )
    return {k: n for k, n in rows}


def link_closed_reason(link: PracticeLink, uses: int) -> Optional[str]:
    """None while the door is open; otherwise the sentence the caller sees."""
    if not link.enabled:
        return "This practice link has been switched off. Ask your coordinator for a new one."
    exp = _aware(link.expires_at)
    if exp and exp < datetime.now(timezone.utc):
        return "This practice link has expired. Ask your coordinator for a new one."
    if link.max_uses is not None and uses >= link.max_uses:
        return "This practice link has reached its limit of calls. Ask your coordinator for a new one."
    return None


# ---------------------------------------------------------------- admin

class LinkIn(BaseModel):
    jd_id: str
    label: Optional[str] = Field(None, max_length=120)
    language: Optional[str] = None
    voice: Optional[str] = None
    max_duration_min: Optional[int] = Field(None, ge=5, le=45)
    expires_days: Optional[int] = Field(None, ge=1, le=365)
    max_uses: Optional[int] = Field(None, ge=1, le=10000)


class LinkPatch(BaseModel):
    enabled: Optional[bool] = None
    label: Optional[str] = Field(None, max_length=120)
    expires_days: Optional[int] = Field(None, ge=0, le=365)   # 0 = never
    max_uses: Optional[int] = Field(None, ge=0, le=10000)     # 0 = unlimited


class LinkOut(BaseModel):
    id: str
    slug: str
    url: str
    jd_id: str
    jd_title: Optional[str]
    label: Optional[str]
    language: Optional[str]
    voice: Optional[str]
    max_duration_min: Optional[int]
    enabled: bool
    expires_at: Optional[datetime]
    max_uses: Optional[int]
    uses: int
    open: bool
    created_by_name: Optional[str]
    created_at: datetime


def _out(db: Session, links: list[PracticeLink]) -> list[LinkOut]:
    uses = _uses(db, [l.id for l in links])
    jd_ids = {l.jd_id for l in links}
    jds = {j.id: j.title for j in db.query(JobDescription).filter(JobDescription.id.in_(jd_ids)).all()} if jd_ids else {}
    by = {l.created_by_id for l in links if l.created_by_id}
    users = {u.id: u.name for u in db.query(User).filter(User.id.in_(by)).all()} if by else {}
    return [LinkOut(
        id=l.id, slug=l.slug, url=link_url(l), jd_id=l.jd_id, jd_title=jds.get(l.jd_id),
        label=l.label, language=l.language, voice=l.voice, max_duration_min=l.max_duration_min,
        enabled=l.enabled, expires_at=l.expires_at, max_uses=l.max_uses, uses=uses.get(l.id, 0),
        open=link_closed_reason(l, uses.get(l.id, 0)) is None,
        created_by_name=users.get(l.created_by_id), created_at=l.created_at,
    ) for l in links]


@admin_router.get("", response_model=list[LinkOut])
def list_links(current: dict = Depends(require("interviews", "view")), db: Session = Depends(get_db)):
    links = db.query(PracticeLink).order_by(PracticeLink.created_at.desc()).all()
    return _out(db, links)


@admin_router.post("", response_model=LinkOut, status_code=201)
def create_link(body: LinkIn, current: dict = Depends(require("interviews", "create")),
                db: Session = Depends(get_db)):
    jd = db.get(JobDescription, body.jd_id)
    if not jd or jd.deleted_at:
        raise HTTPException(404, "Requirement not found")
    if body.language and body.language not in LANGUAGES:
        raise HTTPException(400, "Unknown language")
    if body.voice and body.voice not in VOICES:
        raise HTTPException(400, "Unknown voice")
    plan = jd.interview_plan if isinstance(jd.interview_plan, dict) else {}
    minutes = body.max_duration_min or (plan.get("duration_min") if plan.get("kind") == "practice" else None)
    link = PracticeLink(
        slug=make_slug(), jd_id=jd.id, label=(body.label or "").strip() or None,
        language=body.language, voice=body.voice,
        max_duration_min=max(5, min(45, int(minutes))) if minutes else None,
        expires_at=(datetime.now(timezone.utc) + timedelta(days=body.expires_days)) if body.expires_days else None,
        max_uses=body.max_uses, created_by_id=current["id"],
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    return _out(db, [link])[0]


@admin_router.patch("/{link_id}", response_model=LinkOut)
def patch_link(link_id: str, body: LinkPatch, current: dict = Depends(require("interviews", "create")),
               db: Session = Depends(get_db)):
    link = db.get(PracticeLink, link_id)
    if not link:
        raise HTTPException(404, "Link not found")
    if body.enabled is not None:
        link.enabled = body.enabled
    if body.label is not None:
        link.label = body.label.strip() or None
    if body.expires_days is not None:
        link.expires_at = (datetime.now(timezone.utc) + timedelta(days=body.expires_days)) if body.expires_days else None
    if body.max_uses is not None:
        link.max_uses = body.max_uses or None
    db.commit()
    db.refresh(link)
    return _out(db, [link])[0]


# ---------------------------------------------------------------- public

class PublicLinkOut(BaseModel):
    title: str
    minutes: Optional[int]
    language: Optional[str]
    open: bool
    reason: Optional[str] = None


def _load_link(db: Session, slug: str) -> PracticeLink:
    link = db.query(PracticeLink).filter(PracticeLink.slug == slug).first()
    if not link:
        raise HTTPException(404, "This practice link is not valid")
    return link


@public_router.get("/link/{slug}", response_model=PublicLinkOut)
def read_link(slug: str, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "verify")
    link = _load_link(db, slug)
    jd = db.get(JobDescription, link.jd_id)
    if not jd or jd.deleted_at:
        raise HTTPException(404, "This practice link is not valid")
    settings = get_settings()
    plan = jd.interview_plan if isinstance(jd.interview_plan, dict) else {}
    minutes = link.max_duration_min or (plan.get("duration_min") if plan.get("kind") == "practice" else None) \
        or settings.screener_max_duration_min
    reason = link_closed_reason(link, _uses(db, [link.id]).get(link.id, 0))
    return PublicLinkOut(title=jd.title, minutes=minutes, language=link.language, open=reason is None, reason=reason)


class JoinIn(BaseModel):
    full_name: str = Field(..., max_length=120)
    phone: str = Field(..., max_length=32)
    organisation: Optional[str] = Field(None, max_length=120)
    email: Optional[str] = Field(None, max_length=254)
    website: Optional[str] = None     # honeypot — humans never see it


class JoinOut(BaseModel):
    token: str
    url: str
    resumed: bool = False


def _validate_join(body: JoinIn) -> dict:
    if (body.website or "").strip():
        raise HTTPException(400, "Submission rejected")
    name = " ".join((body.full_name or "").split())[:120]
    if len(name) < 2:
        raise HTTPException(400, "Please tell us your name")
    phone = (body.phone or "").strip()
    phone_norm = normalize_phone(phone) if phone else None
    if not phone_norm or len(phone_norm) < 10:
        raise HTTPException(400, "That phone number doesn't look right — include all digits")
    email = (body.email or "").strip().lower() or None
    if email and (not _EMAIL_RE.match(email) or len(email) > 254):
        raise HTTPException(400, "That email address doesn't look right")
    org = " ".join((body.organisation or "").split())[:120] or None
    return {"full_name": name, "phone": phone[:32], "phone_norm": phone_norm, "email": email, "organisation": org}


def _same_person(a: Optional[str], b: Optional[str]) -> bool:
    """Loose name match: same first name, or one name contained in the other
    ('Poonam' vs 'Poonam Jain'), case- and spacing-insensitive."""
    x = " ".join((a or "").casefold().split())
    y = " ".join((b or "").casefold().split())
    if not x or not y:
        return False
    return x == y or x in y or y in x or x.split()[0] == y.split()[0]


def _find_or_create_candidate(db: Session, f: dict, created_by_id: Optional[str]) -> Candidate:
    cand = None
    if f["email"]:
        cand = (db.query(Candidate)
                .filter(func.lower(Candidate.primary_email) == f["email"], Candidate.deleted_at.is_(None))
                .order_by(Candidate.created_at.asc()).first())
    if not cand:
        # A phone alone is weaker than an email: family members share handsets,
        # so a number match only counts when the names agree too. Otherwise
        # the second joiner would be greeted — and graded — under the first's name.
        for row in (db.query(Candidate)
                    .filter(Candidate.phone_norm == f["phone_norm"], Candidate.deleted_at.is_(None))
                    .order_by(Candidate.created_at.asc()).all()):
            if _same_person(row.full_name, f["full_name"]):
                cand = row
                break
    if cand:
        # Backfill blanks only — never overwrite what a coordinator typed.
        if not cand.primary_email and f["email"]:
            cand.primary_email = f["email"]
        if not cand.primary_phone:
            cand.primary_phone = f["phone"]
        if not cand.phone_norm:
            cand.phone_norm = f["phone_norm"]
        if not cand.current_company and f["organisation"]:
            cand.current_company = f["organisation"]
        return cand
    cand = Candidate(
        full_name=f["full_name"], primary_email=f["email"], primary_phone=f["phone"],
        phone_norm=f["phone_norm"], current_company=f["organisation"],
        source=SOURCE, created_by=created_by_id,
    )
    db.add(cand)
    db.flush()
    return cand


def _resumable(db: Session, cand: Candidate, link: PracticeLink) -> Optional[ScreeningSession]:
    """Their own still-open session through this link, if any: a refresh or a
    dropped tab gets the same room back instead of a second session."""
    now = datetime.now(timezone.utc)
    rows = (db.query(ScreeningSession)
            .filter(ScreeningSession.candidate_id == cand.id,
                    ScreeningSession.practice_link_id == link.id,
                    ScreeningSession.deleted_at.is_(None),
                    ScreeningSession.status.in_(("invited", "in_progress")))
            .order_by(ScreeningSession.created_at.desc()).all())
    for s in rows:
        exp = _aware(s.invite_expires_at)
        if s.invite_token_hash and exp and exp > now:
            return s
    return None


@public_router.post("/link/{slug}/join", response_model=JoinOut)
def join_via_link(slug: str, body: JoinIn, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "identity")       # 10 / minute / IP — a join is a heavier call than a read
    link = _load_link(db, slug)
    jd = db.get(JobDescription, link.jd_id)
    if not jd or jd.deleted_at:
        raise HTTPException(404, "This practice link is not valid")
    uses = _uses(db, [link.id]).get(link.id, 0)
    reason = link_closed_reason(link, uses)
    if reason:
        raise HTTPException(410, reason)
    f = _validate_join(body)
    settings = get_settings()

    cand = _find_or_create_candidate(db, f, link.created_by_id)
    prior = _resumable(db, cand, link)
    if prior is not None:
        token, _ = make_invite_token(prior.id, exp=_aware(prior.invite_expires_at))
        db.commit()
        log.info("practice link %s: %s resumed session %s", link.slug, cand.id, prior.id)
        return JoinOut(token=token, url=f"{settings.frontend_url}/screen?token={token}", resumed=True)

    attempts = (db.query(ScreeningSession)
                .filter(ScreeningSession.candidate_id == cand.id, ScreeningSession.jd_id == jd.id).count())
    plan = jd.interview_plan if isinstance(jd.interview_plan, dict) else {}
    minutes = link.max_duration_min or (plan.get("duration_min") if plan.get("kind") == "practice" else None) \
        or settings.screener_max_duration_min
    minutes = max(5, min(45, int(minutes)))
    now = datetime.now(timezone.utc)
    sess = ScreeningSession(
        candidate_id=cand.id, jd_id=jd.id, status="draft", attempt_no=attempts + 1,
        jd_snapshot={
            "title": jd.title, "description": jd.description,
            "required_skills": jd.required_skills, "nice_to_have_skills": jd.nice_to_have_skills,
            "seniority": jd.seniority, "years_min": jd.years_of_experience_min, "years_max": jd.years_of_experience_max,
        },
        max_duration_min=minutes,
        max_questions=max(3, min(30, round(minutes / 3))),
        created_by_id=link.created_by_id,
        practice_link_id=link.id,
    )
    db.add(sess)
    db.flush()
    try:
        generate_blueprint(db, sess, language=link.language, mode="practice")
        bp = dict(sess.blueprint or {})
        bp["coding_enabled"] = False
        if link.voice:
            bp["voice"] = link.voice
        if link.language:
            bp["language"] = link.language
        bp["via_link"] = link.slug
        sess.blueprint = bp
    except Exception:
        db.rollback()
        log.exception("practice link %s: blueprint failed", link.slug)
        raise HTTPException(502, "Could not set up the call right now — try again in a minute")

    exp = now + timedelta(hours=JOIN_TOKEN_TTL_HOURS)
    token, token_hash = make_invite_token(sess.id, exp=exp)
    sess.invite_token_hash = token_hash
    sess.invite_sent_at = now          # "sent" = handed over on the join page; no email goes out
    sess.invite_expires_at = exp
    sess.status = "invited"
    db.commit()
    log.info("practice link %s: %s (%s) joined as session %s", link.slug, f["full_name"], f["phone_norm"], sess.id)
    return JoinOut(token=token, url=f"{settings.frontend_url}/screen?token={token}")
