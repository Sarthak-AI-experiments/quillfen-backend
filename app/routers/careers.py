"""Careers page — public, no login (Sarthak 2026-09-22).

Candidates browse the requirements a recruiter switched on (`apply_enabled`,
status open) at /apply and apply with a resume. An application becomes an
ordinary profile on the requirement (`jd_assignments`, source = public_apply)
so the recruiter works it exactly like a profile they added by hand — no
second inbox, no second pipeline.

What the public sees is deliberately narrow: title, location, department,
seniority, type, experience band, skills, and the description. Never the
client, rate, budget, priority or who works it.

Abuse controls, since this is the one write endpoint on the internet with no
token: honeypot field, per-IP rate limit, file type + size + text-extraction
check, hard length caps, and one active application per person per role.
"""
import logging
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal, get_db
from app.models.candidate import Candidate
from app.models.document import Document
from app.models.jd import JDAssignment, JobDescription
from app.models.resume import ResumeRun
from app.services import s3 as s3svc
from app.services.activity import log as log_activity
from app.services.candidate_duplicates import normalize_phone
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.notifications import notify
from app.services.resume_analyser import extract_text_from_bytes
from app.services.unsubscribe import unsubscribe_url

log = logging.getLogger(__name__)
router = APIRouter(prefix="/careers", tags=["Careers (public)"])

SOURCE = "public_apply"
MAX_RESUME_BYTES = 10 * 1024 * 1024
RESUME_EXTS = (".pdf", ".doc", ".docx")
CONTENT_TYPES = {
    "pdf": "application/pdf", "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
ACTIVE_STATUSES_EXCLUDED = ("rejected", "withdrawn", "placed")
NOTICE_PERIODS = ("immediate", "15_days", "30_days", "60_days", "90_days", "more")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
_URL_RE = re.compile(r"^https?://", re.I)


# --------------------------------------------------------------------------
# pure helpers (tested without a DB)
# --------------------------------------------------------------------------

class RateLimiter:
    """Sliding-window counter per key, in process memory. Good enough for one
    box; a second instance simply has its own budget. Never blocks reads."""

    def __init__(self, limit: int, window_sec: int):
        self.limit, self.window = limit, window_sec
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: Optional[float] = None) -> bool:
        now = now if now is not None else time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


APPLY_LIMITER = RateLimiter(limit=8, window_sec=3600)


def client_ip(request: Request) -> str:
    """Behind the ALB nginx sees the balancer; the caller is first in XFF."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


class ApplicationError(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field, self.message = field, message


def _clean(v: Optional[str], limit: int) -> Optional[str]:
    v = (v or "").strip()
    return v[:limit] if v else None


def validate_application(*, full_name, email, phone, location, current_title, current_company,
                         years_of_experience, notice_period, expected_ctc, current_ctc,
                         linkedin_url, portfolio_url, cover_note, consent, website) -> dict:
    """Normalise + validate the form. Raises ApplicationError(field, message).
    `website` is the honeypot: humans never see it, bots fill it."""
    if (website or "").strip():
        raise ApplicationError("website", "Submission rejected")
    name = _clean(full_name, 120)
    if not name or len(name) < 2:
        raise ApplicationError("full_name", "Please tell us your name")
    em = (email or "").strip().lower()
    if not _EMAIL_RE.match(em) or len(em) > 254:
        raise ApplicationError("email", "That email address doesn't look right")
    ph = _clean(phone, 32)
    if ph and not re.fullmatch(r"[+()\-.\s\d]{7,32}", ph):
        raise ApplicationError("phone", "That phone number doesn't look right")
    yoe = None
    if years_of_experience not in (None, ""):
        try:
            yoe = int(float(str(years_of_experience)))
        except ValueError:
            raise ApplicationError("years_of_experience", "Experience must be a number of years")
        if yoe < 0 or yoe > 60:
            raise ApplicationError("years_of_experience", "Experience must be between 0 and 60 years")
    np_ = _clean(notice_period, 20)
    if np_ and np_ not in NOTICE_PERIODS:
        raise ApplicationError("notice_period", "Pick a notice period from the list")
    li = _clean(linkedin_url, 300)
    if li and not _URL_RE.match(li):
        li = "https://" + li
    pf = _clean(portfolio_url, 300)
    if pf and not _URL_RE.match(pf):
        pf = "https://" + pf
    if not consent:
        raise ApplicationError("consent", "Please agree to us storing your application")
    return {
        "full_name": name, "email": em, "phone": ph, "phone_norm": normalize_phone(ph) if ph else None,
        "location": _clean(location, 120), "current_title": _clean(current_title, 120),
        "current_company": _clean(current_company, 120), "years_of_experience": yoe,
        "notice_period": np_, "expected_ctc": _clean(expected_ctc, 60), "current_ctc": _clean(current_ctc, 60),
        "linkedin_url": li, "portfolio_url": pf, "cover_note": _clean(cover_note, 3000),
    }


def resume_check(filename: Optional[str], size: int) -> None:
    fn = (filename or "").lower()
    if not fn.endswith(RESUME_EXTS):
        raise ApplicationError("resume", "Upload your resume as a PDF or Word document")
    if size == 0:
        raise ApplicationError("resume", "The resume file is empty")
    if size > MAX_RESUME_BYTES:
        raise ApplicationError("resume", "The resume must be under 10 MB")


def jd_text_for_scoring(jd: JobDescription) -> str:
    """Same shape the analyser builds from a requirement, so a careers-page
    score means the same thing as a recruiter-run one."""
    parts = [f"Title: {jd.title}"]
    if jd.location:
        parts.append(f"Location: {jd.location}")
    if jd.seniority:
        parts.append(f"Seniority: {jd.seniority}")
    if jd.employment_type:
        parts.append(f"Type: {jd.employment_type}")
    if jd.years_of_experience_min is not None or jd.years_of_experience_max is not None:
        lo = jd.years_of_experience_min if jd.years_of_experience_min is not None else 0
        hi = jd.years_of_experience_max if jd.years_of_experience_max is not None else "+"
        parts.append(f"Experience: {lo}–{hi} years")
    if jd.required_skills:
        parts.append("Required skills: " + ", ".join(jd.required_skills))
    if jd.nice_to_have_skills:
        parts.append("Nice to have: " + ", ".join(jd.nice_to_have_skills))
    if jd.description:
        parts.append("\n" + jd.description)
    return "\n".join(parts).strip()


_SEP = r"\s*(?:[-–—|:/@]|\bfor\b|\bat\b|\bwith\b)\s*"


def _name_variants(names) -> list[str]:
    """A client shows up as its full name and as its first distinctive word
    ("Incture Technologies Pvt Ltd" → also "Incture"). Generic words alone
    ("Global", "Systems") never count."""
    generic = {"the", "and", "of", "global", "systems", "technologies", "technology", "solutions", "services",
               "software", "labs", "group", "inc", "ltd", "llc", "pvt", "private", "limited", "corp", "co", "india"}
    out: list[str] = []
    for n in names or []:
        n = (n or "").strip()
        if len(n) < 3:
            continue
        out.append(n)
        first = re.split(r"[\s,.-]+", n)[0]
        if len(first) >= 4 and first.lower() not in generic:
            out.append(first)
    # longest first so "Incture Technologies" is removed before "Incture"
    return sorted(set(out), key=len, reverse=True)


def public_title(title: str, client_names) -> str:
    """Strip a client's name out of a requirement title: "Java Developer -
    Incture" → "Java Developer"; "Incture: AI Engineer" → "AI Engineer";
    "AI Engineer (Nexturn)" → "AI Engineer". Leaves the title alone when the
    client isn't in it. Never returns empty — falls back to the original."""
    t = title or ""
    for name in _name_variants(client_names):
        esc = re.escape(name)
        t2 = re.sub(r"\s*[\(\[]\s*" + esc + r"\s*[\)\]]", "", t, flags=re.I)         # (Nexturn)
        t2 = re.sub(_SEP + esc + r"(?=$|" + _SEP + r")", "", t2, flags=re.I)              # " - Nexturn" at the end / before another sep
        t2 = re.sub(r"^" + esc + _SEP, "", t2, flags=re.I)                                   # "Nexturn: …"
        t2 = re.sub(r"\b" + esc + r"\b", "", t2, flags=re.I)                               # anywhere else
        t = t2
    t = re.sub(r"\s{2,}", " ", t).strip(" -–—|:/@,")
    return t or title


def scrub(text: Optional[str], client_names) -> str:
    """Replace client names inside free text (the description) so a pasted
    client JD doesn't say who the client is."""
    t = text or ""
    for name in _name_variants(client_names):
        t = re.sub(r"\b" + re.escape(name) + r"\b", "our client", t, flags=re.I)
    return t


def public_job(jd: JobDescription, applicants: int = 0, *, detail: bool = False, client_names=()) -> dict:
    """The public projection. Nothing about the client, money or the team —
    including the client's name inside the title or the pasted description.
    A recruiter can pin the public title via custom_fields.public_title."""
    override = ((jd.custom_fields or {}).get("public_title") or "").strip()
    shown_title = override or public_title(jd.title, client_names)
    out = {
        "id": jd.id, "ref": jd.code, "title": shown_title,
        "location": jd.location, "department": jd.department,
        "seniority": jd.seniority, "employment_type": jd.employment_type,
        "years_min": jd.years_of_experience_min, "years_max": jd.years_of_experience_max,
        "required_skills": list(jd.required_skills or []),
        "nice_to_have_skills": list(jd.nice_to_have_skills or []),
        "positions": jd.positions or 1,
        "posted_at": jd.apply_opened_at or jd.published_at or jd.created_at,
        "applicants": applicants,
    }
    if detail:
        out["description"] = scrub(jd.description, client_names)
    return out


# --------------------------------------------------------------------------
# read side
# --------------------------------------------------------------------------

def _listed(db: Session):
    return db.query(JobDescription).filter(
        JobDescription.deleted_at.is_(None),
        JobDescription.status == "open",
        JobDescription.apply_enabled.is_(True),
    )


def _client_names(db: Session, jds) -> dict[str, list[str]]:
    """Per JD: its linked client's name first, then every client company we
    know — a title can name a client the row was never linked to."""
    from app.models.company import Company
    rows = db.query(Company.id, Company.name).filter(
        Company.deleted_at.is_(None), Company.company_type == "client").all()
    all_names = [n for _, n in rows if n]
    by_id = {i: n for i, n in rows}
    out = {}
    for jd in jds:
        linked = by_id.get(jd.client_company_id) if jd.client_company_id else None
        out[jd.id] = ([linked] if linked else []) + [n for n in all_names if n != linked]
    return out


def _applicant_counts(db: Session, jd_ids: list[str]) -> dict[str, int]:
    if not jd_ids:
        return {}
    rows = (
        db.query(JDAssignment.jd_id, func.count(JDAssignment.id))
        .filter(JDAssignment.jd_id.in_(jd_ids), JDAssignment.source == SOURCE,
                JDAssignment.deleted_at.is_(None))
        .group_by(JDAssignment.jd_id).all()
    )
    return {j: n for j, n in rows}


@router.get("/jobs")
def list_jobs(db: Session = Depends(get_db)):
    rows = _listed(db).order_by(
        JobDescription.apply_opened_at.desc().nullslast(), JobDescription.created_at.desc(),
    ).limit(200).all()
    counts = _applicant_counts(db, [r.id for r in rows])
    names = _client_names(db, rows)
    return {"jobs": [public_job(r, counts.get(r.id, 0), client_names=names[r.id]) for r in rows], "total": len(rows)}


@router.get("/jobs/{jd_id}")
def get_job(jd_id: str, db: Session = Depends(get_db)):
    jd = _listed(db).filter(JobDescription.id == jd_id).first()
    if not jd:
        # One answer for missing / closed / not public — nothing to enumerate.
        raise HTTPException(404, "This role is no longer open for applications")
    counts = _applicant_counts(db, [jd.id])
    return public_job(jd, counts.get(jd.id, 0), detail=True, client_names=_client_names(db, [jd])[jd.id])


# --------------------------------------------------------------------------
# write side
# --------------------------------------------------------------------------

def _find_or_create_candidate(db: Session, f: dict) -> Candidate:
    cand = (
        db.query(Candidate)
        .filter(func.lower(Candidate.primary_email) == f["email"], Candidate.deleted_at.is_(None))
        .order_by(Candidate.created_at.asc()).first()
    )
    if not cand and f["phone_norm"]:
        cand = (
            db.query(Candidate)
            .filter(Candidate.phone_norm == f["phone_norm"], Candidate.deleted_at.is_(None))
            .order_by(Candidate.created_at.asc()).first()
        )
    if cand:
        # Backfill blanks only — the applicant's newer word beats an empty
        # field, never a recruiter's deliberate entry.
        if not cand.primary_email:
            cand.primary_email = f["email"]
        for col in ("primary_phone", "location", "current_title", "current_company"):
            key = col if col != "primary_phone" else "phone"
            if not getattr(cand, col) and f.get(key):
                setattr(cand, col, f[key])
        if cand.years_of_experience is None and f["years_of_experience"] is not None:
            cand.years_of_experience = f["years_of_experience"]
        if not cand.phone_norm and f["phone_norm"]:
            cand.phone_norm = f["phone_norm"]
        return cand
    cand = Candidate(
        full_name=f["full_name"], primary_email=f["email"], primary_phone=f["phone"],
        phone_norm=f["phone_norm"], location=f["location"], current_title=f["current_title"],
        current_company=f["current_company"], years_of_experience=f["years_of_experience"],
        source="careers_page",
    )
    db.add(cand)
    db.flush()
    return cand


def _confirm_to_applicant(db: Session, jd: JobDescription, cand: Candidate, a: JDAssignment) -> None:
    settings = get_settings()
    first = (cand.full_name or "").strip().split(" ")[0] or None
    details = [("Role", a.application.get("public_title") or jd.title if a.application else jd.title)]
    if jd.location:
        details.append(("Location", jd.location))
    details.append(("Reference", jd.code))
    ctx = {"candidate_name": cand.full_name, "jd_title": jd.title, "jd_code": jd.code}
    html, text = render_notification(
        audience="candidate", kind="careers_application_received", db=db, template_context=ctx,
        heading="We've received your application",
        recipient_name=first,
        lead=(f"Thanks for applying for {details[0][1]}. A recruiter will read your resume — "
              "a person, not a filter — and get in touch if there's a fit.\n\n"
              "There's nothing more you need to do right now."),
        details=details,
        note="Most applications hear back within two weeks. If the role closes before then, "
             "we keep your profile for similar openings unless you ask us not to.",
        note_label="What happens next",
        cta_url=f"{settings.frontend_url}/apply", cta_label="Browse other roles",
        preheader=f"{details[0][1]} · application received",
        unsubscribe_url=unsubscribe_url(cand.primary_email),
    )
    queue_email(
        db, kind="careers_application_received", to_email=cand.primary_email,
        subject=f"Application received — {details[0][1]}", html=html, text=text, audience="candidate",
        entity_type="jd_profile", entity_id=a.id, dedupe_key=f"careers-apply:{a.id}",
    )


def _notify_team(db: Session, jd: JobDescription, cand: Candidate) -> None:
    # Local import: jds.py is a large router module; we want its helpers, not
    # an import cycle at startup.
    from app.routers.jds import _jd_email_context, _jd_people
    people = _jd_people(db, jd)
    recipients = list(dict.fromkeys([u for ids in people.values() for u in ids]))
    if not recipients:
        return
    ctx = _jd_email_context(db, jd, None)
    ctx.update({"candidate_name": cand.full_name or "A candidate", "actor_name": "Careers page"})
    notify(
        db, user_ids=recipients, actor_id=None, kind="jd_public_application",
        title=f"New applicant on {jd.code}: {cand.full_name}",
        body=None, entity_type="job_description", entity_id=jd.id,
        also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
        party_targets=people, email_context=ctx,
    )


def _score_in_background(assignment_id: str, jd_text: str, resume_text: str, cv_filename: str) -> None:
    """Best-effort match score so the recruiter sees a % on the profile the
    same way they do for analyser-attached ones. Own session, never raises."""
    from app.services.resume_analyser import analyse
    settings = get_settings()
    if settings.llm_provider == "gemini" and not settings.gemini_api_key:
        return
    model = settings.gemini_model if settings.llm_provider == "gemini" else settings.bedrock_model_id
    db = SessionLocal()
    run = None
    try:
        a = db.get(JDAssignment, assignment_id)
        if a is None or a.resume_run_id:
            return
        run = ResumeRun(candidate_id=a.candidate_id, actor_id=None, jd_text=jd_text[:40000],
                        source_cv_filename=cv_filename, status="running")
        db.add(run)
        db.commit()
        out = analyse(jd_text=jd_text, resume_text=resume_text, model=model)
        parsed = out.get("parsed") or {}
        run.status = "succeeded"
        run.score_pct = parsed.get("score_pct")
        run.recommendations = parsed.get("recommendations")
        run.structured_resume = parsed.get("rewritten_resume")
        run.model = out.get("model")
        run.prompt_tokens = out.get("prompt_tokens")
        run.completion_tokens = out.get("completion_tokens")
        run.total_tokens = out.get("total_tokens")
        run.duration_ms = out.get("duration_ms")
        a.resume_run_id = run.id
        # Backfill the candidate's blanks from the parsed resume (same rule as
        # attach-run): stack, years, title, location — never overwrite.
        sr = run.structured_resume or {}
        cand = db.get(Candidate, a.candidate_id)
        if cand is not None:
            stack: list[str] = []
            sg = sr.get("skills_grouped")
            if isinstance(sg, dict):
                for v in sg.values():
                    if isinstance(v, list):
                        stack.extend(str(s) for s in v[:20])
            elif isinstance(sg, list):
                for g in sg:
                    if isinstance(g, dict) and isinstance(g.get("skills"), list):
                        stack.extend(str(s) for s in g["skills"][:20])
                    elif isinstance(g, str):
                        stack.append(g)
            if stack and not cand.tech_stack:
                cand.tech_stack = list(dict.fromkeys(stack))[:30]
            if cand.years_of_experience is None and sr.get("years_experience") is not None:
                try:
                    cand.years_of_experience = int(float(sr["years_experience"]))
                except (TypeError, ValueError):
                    pass
            if not cand.current_title and sr.get("title"):
                cand.current_title = str(sr["title"])[:120]
            if not cand.location and sr.get("location"):
                cand.location = str(sr["location"])[:120]
        db.commit()
    except Exception as e:  # noqa: BLE001 — advisory; the application already exists
        log.warning("careers: background scoring failed for profile %s: %s", assignment_id, str(e)[:200])
        try:
            if run is not None and run.id:
                run.status = "failed"
                run.error = str(e)[:2000]
                db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
    finally:
        db.close()


@router.post("/jobs/{jd_id}/apply", status_code=201)
async def apply(
    jd_id: str,
    request: Request,
    background: BackgroundTasks,
    full_name: str = Form(...),
    email: str = Form(...),
    resume: UploadFile = File(...),
    phone: Optional[str] = Form(None),
    location: Optional[str] = Form(None),
    current_title: Optional[str] = Form(None),
    current_company: Optional[str] = Form(None),
    years_of_experience: Optional[str] = Form(None),
    notice_period: Optional[str] = Form(None),
    expected_ctc: Optional[str] = Form(None),
    current_ctc: Optional[str] = Form(None),
    linkedin_url: Optional[str] = Form(None),
    portfolio_url: Optional[str] = Form(None),
    cover_note: Optional[str] = Form(None),
    consent: bool = Form(False),
    website: Optional[str] = Form(None),   # honeypot — must stay empty
    db: Session = Depends(get_db),
):
    ip = client_ip(request)
    if not APPLY_LIMITER.allow(ip):
        raise HTTPException(429, "Too many applications from this connection — please try again in an hour")
    jd = _listed(db).filter(JobDescription.id == jd_id).first()
    if not jd:
        raise HTTPException(404, "This role is no longer open for applications")
    try:
        f = validate_application(
            full_name=full_name, email=email, phone=phone, location=location, current_title=current_title,
            current_company=current_company, years_of_experience=years_of_experience,
            notice_period=notice_period, expected_ctc=expected_ctc, current_ctc=current_ctc,
            linkedin_url=linkedin_url, portfolio_url=portfolio_url, cover_note=cover_note,
            consent=consent, website=website)
        raw = await resume.read()
        resume_check(resume.filename, len(raw))
        try:
            resume_text = extract_text_from_bytes(raw, resume.filename or "resume.pdf")
        except Exception:  # noqa: BLE001 — pypdf/python-docx raise their own types on corrupt files
            resume_text = ""
        if not (resume_text or "").strip():
            raise ApplicationError("resume", "We couldn't read any text in that file — is it a scanned image? Please upload a text PDF or Word document")
    except ApplicationError as e:
        raise HTTPException(422, {"field": e.field, "message": e.message})

    cand = _find_or_create_candidate(db, f)

    # One active application per person per role. A quiet, friendly answer —
    # not an error — so the page can say "you're already in the queue".
    existing = db.query(JDAssignment).filter(
        JDAssignment.jd_id == jd.id, JDAssignment.candidate_id == cand.id,
        JDAssignment.deleted_at.is_(None), ~JDAssignment.status.in_(ACTIVE_STATUSES_EXCLUDED),
    ).first()
    if existing:
        db.commit()  # any backfilled candidate fields still land
        return {"status": "already_applied", "applied_at": existing.submitted_at}

    filename = (resume.filename or "resume.pdf").replace("/", "_").strip()[:120]
    ctype = resume.content_type or ""
    if not ctype or ctype == "application/octet-stream":
        ctype = CONTENT_TYPES.get(filename.lower().rsplit(".", 1)[-1], "application/octet-stream")
    key = s3svc.make_key("candidate", cand.id, filename)
    s3svc.put_object_bytes(key, raw, ctype)
    doc = Document(entity_type="candidate", entity_id=cand.id, name=filename, s3_key=key,
                   content_type=ctype, size_bytes=len(raw))   # doc_type has a CHECK for BD papers; a resume is plain
    db.add(doc)
    db.flush()
    cand.resume_document_id = doc.id   # the newest resume is the one recruiters open

    application = {
        "notice_period": f["notice_period"], "expected_ctc": f["expected_ctc"], "current_ctc": f["current_ctc"],
        "linkedin_url": f["linkedin_url"], "portfolio_url": f["portfolio_url"], "cover_note": f["cover_note"],
        "location": f["location"], "current_title": f["current_title"], "current_company": f["current_company"],
        "years_of_experience": f["years_of_experience"],
        "public_title": public_job(jd, client_names=_client_names(db, [jd])[jd.id])["title"],
        "applied_at": datetime.now(timezone.utc).isoformat(), "user_agent": (request.headers.get("user-agent") or "")[:200],
    }
    a = JDAssignment(jd_id=jd.id, candidate_id=cand.id, source=SOURCE, application=application,
                     notes="Applied on the careers page")
    db.add(a)
    jd.updated_at = datetime.now(timezone.utc)
    db.flush()
    log_activity(db, entity_type="jd_profile", entity_id=a.id, action="attached", actor_id=None,
                 payload={"jd_id": jd.id, "jd_code": jd.code, "jd_title": jd.title,
                          "candidate_name": cand.full_name, "via": "careers_page"})
    try:
        _confirm_to_applicant(db, jd, cand, a)
    except Exception:  # noqa: BLE001 — a mail hiccup must not lose the application
        log.warning("careers: confirmation email not queued for %s", a.id, exc_info=True)
    try:
        _notify_team(db, jd, cand)
    except Exception:  # noqa: BLE001
        log.warning("careers: team notification failed for %s", a.id, exc_info=True)
    db.commit()

    background.add_task(_score_in_background, a.id, jd_text_for_scoring(jd), resume_text, filename)
    return {"status": "received", "application_id": a.id, "applied_at": a.submitted_at}
