"""Resume analyser: pick a benched candidate + a template + a JD → rewritten CV.

Sync execution. Caller waits ~30s. Replaces the candidate's CV (single source).
Audit row in `resume_runs` for every invocation, regardless of outcome.
"""
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, Integer, case
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin, require_non_candidate
from app.auth.permissions import require
from app.config import get_settings
from app.models.candidate import Candidate
from app.models.document import Document
from app.models.user import User
from app.models.resume import ResumeTemplate, ResumeRun
from app.models.jd import JobDescription, JDAssignment
from app.models.company import Company
from app.schemas.resume import (
    ResumeAnalyzeRequest, ResumeRunOut, ResumeUsageRow,
    ResumeAnalyzeAdhocRequest, ResumeAnalyzeAdhocResponse,
    HtmlTemplateOut, ResumePreviewRequest,
    ResumeAnalyzeHtmlRequest, ResumeAnalyzeHtmlResponse,
    ResumeAnalyzeAsyncOut, ResumeAnalyzeHtmlStatus,
    ResumeAnalyzeAdhocStatus, ParseContactRequest,
    ClientTemplateRow, TemplateMappingOut, TemplateMappingSet,
)
from app.services.activity import log as log_activity

# The house template — used for any client with no mapping of its own. Kept in
# step with the analyser UI's HOUSE_TEMPLATE_CODE.
HOUSE_TEMPLATE_CODE = "house"
from app.services import s3 as s3svc
from app.services.resume_analyser import run_analysis, safe_filename, extract_text_from_bytes
from app.services import resume_renderer
from app.services.resume_renderer_docx import render_docx as render_docx_bytes


router = APIRouter(prefix="/resume", tags=["Resume Analyser"])
settings = get_settings()


def _run_out(db: Session, r: ResumeRun) -> ResumeRunOut:
    cand = db.query(Candidate).filter(Candidate.id == r.candidate_id).first() if r.candidate_id else None
    tmpl = db.query(ResumeTemplate).filter(ResumeTemplate.id == r.template_id).first() if r.template_id else None
    actor = db.query(User).filter(User.id == r.actor_id).first() if r.actor_id else None
    # Which requirement (if any) this run landed on — closes the loop in the
    # My Runs list ("→ JAVA Fintech").
    attached = (
        db.query(JobDescription.id, JobDescription.title)
        .join(JDAssignment, JDAssignment.jd_id == JobDescription.id)
        .filter(JDAssignment.resume_run_id == r.id, JDAssignment.deleted_at.is_(None),
                ~JDAssignment.status.in_(("rejected", "withdrawn")))
        .first()
    )
    # The HTML-template path (the one the team actually uses) stores its
    # template in `html_template_code`, not `template_id` — that column is
    # only set by the uploaded-DOCX flow. Fall back to the renderer registry
    # so the Usage table shows a real name instead of "—".
    template_label = tmpl.name if tmpl else None
    if not template_label and r.html_template_code:
        html_tpl = resume_renderer.get_template(r.html_template_code)
        template_label = html_tpl.name if html_tpl else r.html_template_code
    return ResumeRunOut(
        id=r.id, candidate_id=r.candidate_id,
        candidate_name=cand.full_name if cand else "Ad-hoc",
        template_id=r.template_id,
        template_name=template_label,
        actor_id=r.actor_id,
        actor_name=actor.name if actor else None,
        source_cv_filename=r.source_cv_filename,
        jd_filename=r.jd_filename,
        jd_excerpt=(" ".join((r.jd_text or "").split())[:160] or None),
        attached_jd_id=attached.id if attached else None,
        attached_jd_title=attached.title if attached else None,
        status=r.status, error=r.error,
        score_pct=r.score_pct,
        recommendations=(r.recommendations or []),
        output_s3_key=r.output_s3_key, output_filename=r.output_filename,
        model=r.model,
        prompt_tokens=r.prompt_tokens, completion_tokens=r.completion_tokens,
        total_tokens=r.total_tokens, duration_ms=r.duration_ms,
        created_at=r.created_at,
    )


@router.post("/analyze", response_model=ResumeRunOut)
def analyze(
    data: ResumeAnalyzeRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("resume_analyzer", "edit")),
):
    """End-to-end analysis: rewrites the candidate's CV against the JD using the
    chosen template. The new docx replaces the candidate's resume_document_id;
    a ResumeRun row records score, recommendations, tokens, and timing."""
    cand = db.query(Candidate).filter(Candidate.id == data.candidate_id, Candidate.deleted_at.is_(None)).first()
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found")

    # Must have a CV on file (bench requires it)
    src_doc: Optional[Document] = None
    if cand.resume_document_id:
        src_doc = db.query(Document).filter(Document.id == cand.resume_document_id, Document.deleted_at.is_(None)).first()
    if not src_doc:
        raise HTTPException(status_code=400, detail="Candidate has no CV on file. Upload one first.")

    tmpl = db.query(ResumeTemplate).filter(
        ResumeTemplate.id == data.template_id, ResumeTemplate.deleted_at.is_(None), ResumeTemplate.active == True,  # noqa: E712
    ).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found or inactive")

    # JD source priority: saved JD by id → pasted text → uploaded file
    jd_text = ""
    jd_filename = data.jd_filename
    if data.jd_id:
        from app.models.jd import JobDescription
        jd = db.query(JobDescription).filter(
            JobDescription.id == data.jd_id, JobDescription.deleted_at.is_(None),
        ).first()
        if not jd:
            raise HTTPException(status_code=404, detail="Saved JD not found")
        # Compose a synthetic JD text from the structured fields so the LLM sees
        # everything the recruiter captured.
        parts = [f"# {jd.title}"]
        if jd.location: parts.append(f"Location: {jd.location}")
        if jd.seniority: parts.append(f"Seniority: {jd.seniority}")
        if jd.employment_type: parts.append(f"Type: {jd.employment_type}")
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
        jd_text = "\n".join(parts).strip()
        jd_filename = f"{jd.code}.txt"
    elif data.jd_text and data.jd_text.strip():
        jd_text = data.jd_text.strip()
    elif data.jd_s3_key:
        try:
            jd_bytes = s3svc.get_object_bytes(data.jd_s3_key)
            jd_text = extract_text_from_bytes(jd_bytes, data.jd_filename or "jd.pdf")
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Could not read JD: {e}")
    if not jd_text:
        raise HTTPException(status_code=400, detail="Provide jd_id, jd_text, or jd_s3_key + jd_filename")

    if not settings.gemini_api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY is not configured on the server")

    # Open the run row up front so we always have an audit trail even on failure.
    run = ResumeRun(
        candidate_id=cand.id, template_id=tmpl.id, actor_id=current["id"],
        jd_text=jd_text[:40000],  # cap stored text
        jd_filename=jd_filename,
        source_cv_s3_key=src_doc.s3_key, source_cv_filename=src_doc.name,
        status="running",
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    try:
        cv_bytes = s3svc.get_object_bytes(src_doc.s3_key)
        tmpl_bytes = s3svc.get_object_bytes(tmpl.s3_key)
        result = run_analysis(
            cv_bytes=cv_bytes, cv_filename=src_doc.name,
            jd_text=jd_text,
            template_bytes=tmpl_bytes,
        )
    except Exception as e:
        run.status = "failed"
        run.error = str(e)[:2000]
        db.commit()
        raise HTTPException(status_code=500, detail=f"Analysis failed: {e}")

    # Persist the rewritten docx — REPLACES the candidate's CV (you confirmed
    # we keep only one CV).
    out_filename = f"{safe_filename(cand.full_name or 'resume')}_{datetime.now(timezone.utc).strftime('%Y%m%d')}.docx"
    out_s3_key = f"resumes/{cand.id}/{run.id}.docx"
    s3svc.put_object_bytes(
        out_s3_key, result["rendered_bytes"],
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

    new_doc = Document(
        entity_type="candidate", entity_id=cand.id,
        name=out_filename, s3_key=out_s3_key,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=len(result["rendered_bytes"]),
        uploaded_by=current["id"],
    )
    db.add(new_doc)
    db.flush()
    cand.resume_document_id = new_doc.id

    run.status = "succeeded"
    run.score_pct = result["score_pct"]
    run.recommendations = result["recommendations"]
    run.structured_resume = result["structured_resume"]
    run.output_s3_key = out_s3_key
    run.output_filename = out_filename
    run.model = result["model"]
    run.prompt_tokens = result["prompt_tokens"]
    run.completion_tokens = result["completion_tokens"]
    run.total_tokens = result["total_tokens"]
    run.duration_ms = result["duration_ms"]

    db.commit()
    db.refresh(run)
    return _run_out(db, run)


# ─── Helpers shared by the adhoc + HTML flows ─────────────────────────────
def _resolve_jd_text(
    db: Session,
    jd_id: Optional[str],
    jd_text: Optional[str],
    jd_s3_key: Optional[str],
    jd_filename: Optional[str],
) -> str:
    """Priority: jd_id > jd_text > jd_s3_key. Returns the textual JD, or "" if
    none provided (callers may treat empty JD as a pure format/template switch)."""
    if jd_id:
        from app.models.jd import JobDescription
        jd = db.query(JobDescription).filter(
            JobDescription.id == jd_id, JobDescription.deleted_at.is_(None),
        ).first()
        if not jd:
            raise HTTPException(status_code=404, detail="Saved JD not found")
        parts = [f"# {jd.title}"]
        if jd.location: parts.append(f"Location: {jd.location}")
        if jd.seniority: parts.append(f"Seniority: {jd.seniority}")
        if jd.employment_type: parts.append(f"Type: {jd.employment_type}")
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
    if jd_text and jd_text.strip():
        return jd_text.strip()
    if jd_s3_key:
        try:
            jd_bytes = s3svc.get_object_bytes(jd_s3_key)
            return extract_text_from_bytes(jd_bytes, jd_filename or "jd.pdf")
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Could not read JD: {e}")
    return ""


# ─── HTML-template flow (option-2 architecture) ───────────────────────────
@router.get("/html-templates", response_model=List[HtmlTemplateOut])
def list_html_templates(_: dict = Depends(require("resume_analyzer", "view"))):
    return [
        HtmlTemplateOut(code=t.code, name=t.name, description=t.description)
        for t in resume_renderer.list_templates()
    ]


def _template_mapping(db: Session) -> TemplateMappingOut:
    rows = (
        db.query(Company)
        .filter(Company.company_type == "client", Company.deleted_at.is_(None))
        .order_by(Company.name)
        .all()
    )
    return TemplateMappingOut(
        house_template_code=HOUSE_TEMPLATE_CODE,
        clients=[
            ClientTemplateRow(
                company_id=c.id, company_name=c.name,
                template_code=c.resume_template_code,
            )
            for c in rows
        ],
    )


@router.get("/template-mapping", response_model=TemplateMappingOut)
def get_template_mapping(
    db: Session = Depends(get_db),
    _: dict = Depends(require("resume_analyzer", "view")),
):
    """Every client and the template its resumes are built with. One template
    serves many clients (e.g. two clients sharing one template); unmapped clients fall back
    to the house template at run time."""
    return _template_mapping(db)


@router.put("/template-mapping", response_model=TemplateMappingOut)
def set_template_mapping(
    body: TemplateMappingSet,
    db: Session = Depends(get_db),
    current: dict = Depends(require("resume_analyzer", "edit")),
):
    """Assign a template to many clients at once (or clear it with null).
    Only the named clients change — everything else is left alone."""
    valid = {t.code for t in resume_renderer.list_templates()}
    if body.template_code is not None and body.template_code not in valid:
        raise HTTPException(status_code=400, detail=f"Unknown template: {body.template_code}")
    if not body.company_ids:
        raise HTTPException(status_code=400, detail="Pick at least one client")
    rows = (
        db.query(Company)
        .filter(Company.id.in_(body.company_ids), Company.deleted_at.is_(None))
        .all()
    )
    for c in rows:
        before = c.resume_template_code
        if before == body.template_code:
            continue
        c.resume_template_code = body.template_code
        log_activity(
            db, entity_type="company", entity_id=c.id, action="template_mapped",
            actor_id=current["id"],
            payload={"from": before, "to": body.template_code, "name": c.name},
        )
    db.commit()
    return _template_mapping(db)


@router.post("/render-preview")
def render_preview(
    body: ResumePreviewRequest,
    _: dict = Depends(require("resume_analyzer", "edit")),
):
    """Render an HTML preview from an already-produced resume JSON. Used by
    the analyser UI to live-preview edits without a fresh LLM call."""
    if not resume_renderer.get_template(body.template_code):
        raise HTTPException(status_code=404, detail="Template not found")
    try:
        html = resume_renderer.render_html(body.template_code, body.resume)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Render failed: {e}")
    return {"html": html}


def _do_analyze_html(
    data: ResumeAnalyzeHtmlRequest,
    db: Session,
    actor_id: Optional[str],
    *,
    run: Optional[ResumeRun] = None,
) -> ResumeAnalyzeHtmlResponse:
    """The actual heavy work: LLM analysis, HTML/PDF/DOCX render, S3 upload,
    audit-row persistence. Used by both the sync endpoint and the async
    background worker.

    If `run` is provided (async path), this updates that row in-place;
    otherwise it creates a new succeeded row at the end (sync path).
    """
    import uuid

    if not resume_renderer.get_template(data.template_code):
        raise HTTPException(status_code=404, detail="Template not found")

    jd_text = _resolve_jd_text(db, data.jd_id, data.jd_text, data.jd_s3_key, data.jd_filename)
    if not settings.gemini_api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY is not configured on the server")

    # Run LLM
    cv_bytes = s3svc.get_object_bytes(data.cv_s3_key)
    from app.services.resume_analyser import analyse, extract_text_from_bytes as _ext
    resume_text = _ext(cv_bytes, data.cv_filename)
    llm = analyse(
        jd_text=jd_text, resume_text=resume_text,
        model=settings.gemini_model or "gemini-2.5-flash",
        template_code=data.template_code,
    )

    parsed = llm["parsed"]
    rewritten = parsed.get("rewritten_resume") or {}
    score_pct = parsed.get("score_pct")
    recommendations = parsed.get("recommendations") or []
    score_before = llm.get("score_before")
    score_after = llm.get("score_after")
    applied = llm.get("applied_recommendations") or []
    rewritten_for_render = dict(rewritten)
    rewritten_for_render.setdefault("recommendations", recommendations)

    preview_html = resume_renderer.render_html(data.template_code, rewritten_for_render)
    preview_html_highlighted = resume_renderer.render_html(
        data.template_code, rewritten_for_render, original_text=resume_text,
    )
    pdf_bytes = resume_renderer.render_pdf(data.template_code, rewritten_for_render)
    docx_bytes = render_docx_bytes(data.template_code, rewritten_for_render)

    stamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
    rid = uuid.uuid4()
    pdf_filename = f"resume_{stamp}.pdf"
    pdf_key = f"resumes/_html/{rid}.pdf"
    s3svc.put_object_bytes(pdf_key, pdf_bytes, content_type="application/pdf")
    pdf_url = s3svc.presign_get(pdf_key, pdf_filename, expires=600)

    docx_filename = f"resume_{stamp}.docx"
    docx_key = f"resumes/_html/{rid}.docx"
    s3svc.put_object_bytes(
        docx_key, docx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    docx_url = s3svc.presign_get(docx_key, docx_filename, expires=600)

    # Persist results onto the run row. Async path: update existing row.
    # Sync path: create a fresh succeeded row (best-effort audit).
    if run is not None:
        run.status = "succeeded"
        run.score_pct = score_after if score_after is not None else score_pct
        run.recommendations = recommendations
        run.structured_resume = rewritten
        run.output_s3_key = pdf_key
        run.output_filename = pdf_filename
        run.model = llm.get("model")
        run.total_tokens = llm.get("total_tokens")
        run.duration_ms = llm.get("duration_ms")
        db.commit()
    else:
        try:
            new_run = ResumeRun(
                candidate_id=None,
                template_id=None,
                html_template_code=data.template_code,
                actor_id=actor_id,
                jd_text=(jd_text or "")[:40000],
                jd_filename=data.jd_filename,
                source_cv_s3_key=data.cv_s3_key,
                source_cv_filename=data.cv_filename,
                status="succeeded",
                score_pct=score_after if score_after is not None else score_pct,
                recommendations=recommendations,
                structured_resume=rewritten,
                output_s3_key=pdf_key,
                output_filename=pdf_filename,
                model=llm.get("model"),
                total_tokens=llm.get("total_tokens"),
                duration_ms=llm.get("duration_ms"),
            )
            db.add(new_run)
            db.commit()
        except Exception as e:
            db.rollback()
            import logging
            logging.getLogger(__name__).warning("ResumeRun audit insert failed: %s", e)

    return ResumeAnalyzeHtmlResponse(
        score_pct=score_pct,
        score_before=score_before,
        score_after=score_after,
        recommendations=recommendations,
        applied_recommendations=applied,
        resume=rewritten,
        preview_html=preview_html,
        preview_html_highlighted=preview_html_highlighted,
        pdf_url=pdf_url,
        pdf_filename=pdf_filename,
        docx_url=docx_url,
        docx_filename=docx_filename,
        model=llm.get("model"),
        total_tokens=llm.get("total_tokens"),
        duration_ms=llm.get("duration_ms"),
    )


@router.post("/analyze-html", response_model=ResumeAnalyzeHtmlResponse)
def analyze_html(
    data: ResumeAnalyzeHtmlRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("resume_analyzer", "edit")),
):
    """End-to-end ad-hoc analysis using an HTML template. Runs the LLM,
    renders HTML preview + PDF, returns both. Sync — caller waits."""
    try:
        return _do_analyze_html(data, db, current["id"])
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Analysis failed: {e}")


@router.post("/analyze-html-async", response_model=ResumeAnalyzeAsyncOut)
def analyze_html_async(
    data: ResumeAnalyzeHtmlRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("resume_analyzer", "edit")),
):
    """Enqueue an HTML-template analysis. Returns immediately with a run_id.
    Poll GET /resume/analyze-html-async/{run_id} for status + result.

    Jobs are picked up by a process-wide worker pool ([[resume_worker]]) so
    multiple users can submit batches simultaneously — neither waits for the
    other's queue to drain."""
    if not resume_renderer.get_template(data.template_code):
        raise HTTPException(status_code=404, detail="Template not found")

    # Resolve JD up front so the worker can rebuild the request from the row
    # alone — no in-memory state needed across the request boundary.
    jd_text = _resolve_jd_text(db, data.jd_id, data.jd_text, data.jd_s3_key, data.jd_filename)

    run = ResumeRun(
        candidate_id=None,
        template_id=None,
        html_template_code=data.template_code,
        actor_id=current["id"],
        jd_text=(jd_text or "")[:40000] or None,
        jd_filename=data.jd_filename,
        source_cv_s3_key=data.cv_s3_key,
        source_cv_filename=data.cv_filename,
        status="queued",
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    from app.services.resume_worker import submit_run
    submit_run(run.id)
    return ResumeAnalyzeAsyncOut(run_id=run.id, status=run.status)


@router.get("/analyze-html-async/{run_id}", response_model=ResumeAnalyzeHtmlStatus)
def analyze_html_async_status(
    run_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("resume_analyzer", "edit")),
):
    """Poll endpoint. Returns status; once `succeeded`, includes the same
    payload shape the sync endpoint returns (re-presigning fresh URLs and
    re-rendering preview HTML from the stored structured_resume)."""
    run = db.query(ResumeRun).filter(ResumeRun.id == run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    if run.status in ("queued", "running"):
        queue_position = None
        queue_size = None
        if run.status == "queued":
            # Position among rows still queued, ordered by created_at (FIFO).
            queue_size = db.query(ResumeRun).filter(ResumeRun.status == "queued").count()
            queue_position = db.query(ResumeRun).filter(
                ResumeRun.status == "queued",
                ResumeRun.created_at <= run.created_at,
            ).count()
        return ResumeAnalyzeHtmlStatus(
            run_id=run.id, status=run.status,
            queue_position=queue_position, queue_size=queue_size,
        )
    if run.status == "failed":
        return ResumeAnalyzeHtmlStatus(run_id=run.id, status="failed", error=run.error)

    # succeeded — rebuild the response from stored fields.
    rewritten = run.structured_resume or {}
    rewritten_for_render = dict(rewritten)
    rewritten_for_render.setdefault("recommendations", run.recommendations or [])
    template_code = run.html_template_code
    preview_html = ""
    if template_code and resume_renderer.get_template(template_code):
        try:
            preview_html = resume_renderer.render_html(template_code, rewritten_for_render)
        except Exception:
            preview_html = ""

    pdf_url = ""
    if run.output_s3_key:
        pdf_url = s3svc.presign_get(run.output_s3_key, run.output_filename or "resume.pdf", expires=600)
    # The DOCX sibling is stored under the same uuid with .docx extension.
    docx_url = None
    docx_filename = None
    if run.output_s3_key and run.output_s3_key.endswith(".pdf"):
        docx_key = run.output_s3_key[:-4] + ".docx"
        docx_filename = (run.output_filename or "resume.pdf").rsplit(".", 1)[0] + ".docx"
        try:
            docx_url = s3svc.presign_get(docx_key, docx_filename, expires=600)
        except Exception:
            docx_url = None

    result = ResumeAnalyzeHtmlResponse(
        score_pct=run.score_pct,
        score_before=None,
        score_after=run.score_pct,
        recommendations=run.recommendations or [],
        applied_recommendations=[],
        resume=rewritten,
        preview_html=preview_html,
        preview_html_highlighted=None,
        pdf_url=pdf_url,
        pdf_filename=run.output_filename or "resume.pdf",
        docx_url=docx_url,
        docx_filename=docx_filename,
        model=run.model,
        total_tokens=run.total_tokens,
        duration_ms=run.duration_ms,
    )
    return ResumeAnalyzeHtmlStatus(run_id=run.id, status=run.status, result=result)


def _do_analyze_adhoc(
    data: ResumeAnalyzeAdhocRequest,
    db: Session,
    actor_id: Optional[str],
    *,
    run: Optional[ResumeRun] = None,
) -> ResumeAnalyzeAdhocResponse:
    """Shared heavy-work for the DOCX-template adhoc analyser. Used by the
    sync endpoint and by the async worker.

    If `run` is provided (async path), updates that row in-place; otherwise
    the sync path doesn't persist a row at all (it's stateless by design)."""
    import uuid

    tmpl = db.query(ResumeTemplate).filter(
        ResumeTemplate.id == data.template_id, ResumeTemplate.deleted_at.is_(None), ResumeTemplate.active == True,  # noqa: E712
    ).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found or inactive")

    jd_text = _resolve_jd_text(db, data.jd_id, data.jd_text, data.jd_s3_key, data.jd_filename)
    if not jd_text:
        raise HTTPException(status_code=400, detail="Provide jd_id, jd_text, or jd_s3_key + jd_filename")

    if not settings.gemini_api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY is not configured on the server")

    cv_bytes = s3svc.get_object_bytes(data.cv_s3_key)
    tmpl_bytes = s3svc.get_object_bytes(tmpl.s3_key)
    result = run_analysis(
        cv_bytes=cv_bytes, cv_filename=data.cv_filename,
        jd_text=jd_text,
        template_bytes=tmpl_bytes,
    )

    out_filename = f"resume_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.docx"
    out_s3_key = f"resumes/_adhoc/{uuid.uuid4()}.docx"
    s3svc.put_object_bytes(
        out_s3_key, result["rendered_bytes"],
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    url = s3svc.presign_get(out_s3_key, out_filename, expires=600)

    if run is not None:
        run.status = "succeeded"
        run.score_pct = result.get("score_pct")
        run.recommendations = result.get("recommendations") or []
        run.structured_resume = result.get("structured_resume")
        run.output_s3_key = out_s3_key
        run.output_filename = out_filename
        run.model = result.get("model")
        run.prompt_tokens = result.get("prompt_tokens")
        run.completion_tokens = result.get("completion_tokens")
        run.total_tokens = result.get("total_tokens")
        run.duration_ms = result.get("duration_ms")
        db.commit()

    return ResumeAnalyzeAdhocResponse(
        score_pct=result.get("score_pct"),
        recommendations=result.get("recommendations") or [],
        output_url=url,
        output_filename=out_filename,
        model=result.get("model"),
        total_tokens=result.get("total_tokens"),
        duration_ms=result.get("duration_ms"),
    )


@router.post("/analyze-adhoc", response_model=ResumeAnalyzeAdhocResponse)
def analyze_adhoc(
    data: ResumeAnalyzeAdhocRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("resume_analyzer", "edit")),
):
    """Stateless variant of /analyze. CV + JD are sourced entirely from the request.
    Result is rendered to a temp S3 key and returned as a short-lived presigned URL.
    Nothing is persisted to a candidate or a ResumeRun row."""
    try:
        return _do_analyze_adhoc(data, db, current["id"])
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Analysis failed: {e}")


@router.post("/analyze-adhoc-async", response_model=ResumeAnalyzeAsyncOut)
def analyze_adhoc_async(
    data: ResumeAnalyzeAdhocRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("resume_analyzer", "edit")),
):
    """Enqueue a DOCX-template adhoc analysis. Returns immediately with a run_id.
    Poll GET /resume/analyze-adhoc-async/{run_id} for status + result.

    Uses the same process-wide worker pool as the HTML async path so a slow
    LLM render no longer pins an HTTP connection through nginx/CloudFront."""
    tmpl = db.query(ResumeTemplate).filter(
        ResumeTemplate.id == data.template_id, ResumeTemplate.deleted_at.is_(None), ResumeTemplate.active == True,  # noqa: E712
    ).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found or inactive")

    jd_text = _resolve_jd_text(db, data.jd_id, data.jd_text, data.jd_s3_key, data.jd_filename)

    run = ResumeRun(
        candidate_id=None,
        template_id=tmpl.id,            # signals DOCX path to the worker
        html_template_code=None,
        actor_id=current["id"],
        jd_text=(jd_text or "")[:40000] or None,
        jd_filename=data.jd_filename,
        source_cv_s3_key=data.cv_s3_key,
        source_cv_filename=data.cv_filename,
        status="queued",
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    from app.services.resume_worker import submit_run
    submit_run(run.id)
    return ResumeAnalyzeAsyncOut(run_id=run.id, status=run.status)


@router.get("/analyze-adhoc-async/{run_id}", response_model=ResumeAnalyzeAdhocStatus)
def analyze_adhoc_async_status(
    run_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("resume_analyzer", "edit")),
):
    """Poll endpoint for DOCX adhoc async. Re-presigns the output URL on each
    poll so the link is always fresh."""
    run = db.query(ResumeRun).filter(ResumeRun.id == run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    if run.status in ("queued", "running"):
        queue_position = None
        queue_size = None
        if run.status == "queued":
            queue_size = db.query(ResumeRun).filter(ResumeRun.status == "queued").count()
            queue_position = db.query(ResumeRun).filter(
                ResumeRun.status == "queued",
                ResumeRun.created_at <= run.created_at,
            ).count()
        return ResumeAnalyzeAdhocStatus(
            run_id=run.id, status=run.status,
            queue_position=queue_position, queue_size=queue_size,
        )
    if run.status == "failed":
        return ResumeAnalyzeAdhocStatus(run_id=run.id, status="failed", error=run.error)

    # succeeded — rebuild a presigned download URL from the stored key.
    url = ""
    if run.output_s3_key:
        url = s3svc.presign_get(run.output_s3_key, run.output_filename or "resume.docx", expires=600)

    result = ResumeAnalyzeAdhocResponse(
        score_pct=run.score_pct,
        recommendations=run.recommendations or [],
        output_url=url,
        output_filename=run.output_filename or "resume.docx",
        model=run.model,
        total_tokens=run.total_tokens,
        duration_ms=run.duration_ms,
    )
    return ResumeAnalyzeAdhocStatus(run_id=run.id, status=run.status, result=result)


@router.post("/parse-contact")
def parse_contact(
    data: ParseContactRequest,
    current: dict = Depends(require("jds", "edit")),
):
    """Prefill name/email/phone from an uploaded resume for the Add-profile
    form. Uses the text layer (PyPDF / python-docx) — no OCR: a scanned-image
    PDF simply returns nothing and the recruiter types as before. Best-effort
    by design; never fails the caller.

    The parsing itself lives in services/resume_contact so the vendor-email
    intake shares it — two copies would drift."""
    from app.services.resume_contact import parse_contact_bytes
    try:
        raw = s3svc.get_object_bytes(data.cv_s3_key)
    except Exception:
        return {"name": None, "email": None, "phone": None}
    return parse_contact_bytes(raw, data.cv_filename or data.cv_s3_key).as_dict()


@router.get("/runs", response_model=List[ResumeRunOut])
def list_runs(
    candidate_id: Optional[str] = None,
    actor_id: Optional[str] = None,    # "me" → self
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
    current: dict = Depends(require("resume_analyzer", "view")),
):
    """List analyser runs. Members see their own; managers/admins see all."""
    q = db.query(ResumeRun)
    if candidate_id:
        q = q.filter(ResumeRun.candidate_id == candidate_id)
    target_actor = current["id"] if actor_id == "me" else actor_id
    if target_actor:
        q = q.filter(ResumeRun.actor_id == target_actor)
    elif current["profile_name"] not in ("Administrator", "Manager"):
        q = q.filter(ResumeRun.actor_id == current["id"])
    rows = q.order_by(ResumeRun.created_at.desc()).offset(offset).limit(limit).all()
    return [_run_out(db, r) for r in rows]


@router.get("/runs/{run_id}/download")
def download_run_output(run_id: str, db: Session = Depends(get_db), _: dict = Depends(require("resume_analyzer", "view"))):
    r = db.query(ResumeRun).filter(ResumeRun.id == run_id).first()
    if not r or not r.output_s3_key:
        raise HTTPException(status_code=404, detail="Output not available")
    url = s3svc.presign_get(r.output_s3_key, r.output_filename or "resume.docx")
    return {"url": url}


# ─── Usage report ────────────────────────────────────────────────────
@router.get("/usage", response_model=List[ResumeUsageRow])
def usage(
    db: Session = Depends(get_db),
    _: dict = Depends(require("resume_analyzer", "view", min_scope="all")),
):
    """Per-user usage roll-up. Counts of total / succeeded / failed runs +
    sum tokens + average score."""
    succeeded_expr = func.sum(case((ResumeRun.status == "succeeded", 1), else_=0))
    failed_expr = func.sum(case((ResumeRun.status == "failed", 1), else_=0))
    rows = (
        db.query(
            ResumeRun.actor_id,
            func.count(ResumeRun.id),
            succeeded_expr,
            failed_expr,
            func.coalesce(func.sum(ResumeRun.total_tokens), 0),
            func.avg(ResumeRun.score_pct),
        )
        .group_by(ResumeRun.actor_id)
        .all()
    )
    out: List[ResumeUsageRow] = []
    user_map = {u.id: u.name for u in db.query(User.id, User.name).all()}
    for actor_id, total, ok, failed, tokens, avg in rows:
        if not actor_id:
            continue
        out.append(ResumeUsageRow(
            actor_id=actor_id, actor_name=user_map.get(actor_id),
            runs=int(total or 0),
            succeeded=int(ok or 0),
            failed=int(failed or 0),
            total_tokens=int(tokens or 0),
            avg_score_pct=float(avg) if avg is not None else None,
        ))
    out.sort(key=lambda r: r.runs, reverse=True)
    return out
