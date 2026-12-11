"""In-process worker pool that drains `queued` ResumeRun rows.

Why this exists: FastAPI's BackgroundTasks is bound to the request lifecycle
and shares the anyio thread pool. Under load (e.g. two users each enqueuing a
batch of CVs) jobs back up behind the request that submitted them, and the
client sees "API expiring" / gateway timeouts even though the actual response
returned fast.

This module owns a long-lived ThreadPoolExecutor that picks up queued runs
from the DB and processes them concurrently, independent of any HTTP request.
Submitting a job is just an INSERT + a thread-pool submit — no waiting.

Singleton: started lazily on first submit. If the API process restarts mid-run,
a tiny reaper rehydrates any rows stuck in `running`/`queued` on startup of
the next submit and re-queues them.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from app.config import get_settings

log = logging.getLogger(__name__)
_settings = get_settings()

# Sized to allow several users to process resumes in parallel. Each job is
# mostly I/O bound (Gemini, S3, PDF render) so threads are fine.
_MAX_WORKERS = int(getattr(_settings, "resume_worker_concurrency", 0) or 8)

_executor: Optional[ThreadPoolExecutor] = None
_lock = threading.Lock()
_rehydrated = False


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        with _lock:
            if _executor is None:
                _executor = ThreadPoolExecutor(
                    max_workers=_MAX_WORKERS,
                    thread_name_prefix="resume-worker",
                )
                log.info("Resume worker pool started with %d workers", _MAX_WORKERS)
    return _executor


def _rehydrate_orphans_once() -> None:
    """On first submit after process start, re-queue any rows stuck in
    `running` or `queued` (left behind by a previous process crash/restart)."""
    global _rehydrated
    if _rehydrated:
        return
    with _lock:
        if _rehydrated:
            return
        _rehydrated = True
    try:
        from app.database import SessionLocal
        from app.models.resume import ResumeRun
        db = SessionLocal()
        try:
            # Both HTML async (`html_template_code`) and DOCX adhoc async
            # (`template_id` set + `candidate_id` null) live in this table.
            # The plain /analyze flow also writes ResumeRun rows but with a
            # `candidate_id` — those are sync-only and should NOT be replayed.
            from sqlalchemy import or_
            orphans = db.query(ResumeRun).filter(
                ResumeRun.status.in_(("queued", "running")),
                ResumeRun.candidate_id.is_(None),
                or_(
                    ResumeRun.html_template_code.isnot(None),
                    ResumeRun.template_id.isnot(None),
                ),
            ).all()
            count = 0
            for r in orphans:
                # Re-enqueue. Reset status to queued so the worker picks it up cleanly.
                r.status = "queued"
                count += 1
            if count:
                db.commit()
                for r in orphans:
                    _get_executor().submit(_process_run, r.id)
                log.info("Re-queued %d orphaned resume run(s) on startup", count)
        finally:
            db.close()
    except Exception:
        log.exception("Resume worker rehydrate failed")


def submit_run(run_id: str) -> None:
    """Hand a queued ResumeRun off to the background pool. Returns immediately."""
    _rehydrate_orphans_once()
    _get_executor().submit(_process_run, run_id)


def _process_run(run_id: str) -> None:
    """Worker entrypoint. Opens its own DB session, rebuilds the request from
    the persisted row, runs the analysis, writes results back.

    Dispatch:
      • `html_template_code` set → HTML async flow (analyze-html-async)
      • `template_id` set        → DOCX adhoc async flow (analyze-adhoc-async)
    """
    from app.database import SessionLocal
    from app.models.resume import ResumeRun
    from app.schemas.resume import ResumeAnalyzeHtmlRequest, ResumeAnalyzeAdhocRequest
    # Local import to avoid an import cycle (router imports this module).
    from app.routers.resume_analyzer import _do_analyze_html, _do_analyze_adhoc

    db = SessionLocal()
    try:
        run = db.query(ResumeRun).filter(ResumeRun.id == run_id).first()
        if not run:
            log.warning("Resume worker: run %s vanished before processing", run_id)
            return
        # Skip if already terminal — defends against double-submit on rehydrate.
        if run.status in ("succeeded", "failed"):
            return

        run.status = "running"
        db.commit()

        if run.html_template_code:
            data = ResumeAnalyzeHtmlRequest(
                template_code=run.html_template_code,
                cv_s3_key=run.source_cv_s3_key,
                cv_filename=run.source_cv_filename or "resume.pdf",
                jd_text=run.jd_text,
                jd_filename=run.jd_filename,
            )
            _do_analyze_html(data, db, run.actor_id, run=run)
        elif run.template_id:
            data = ResumeAnalyzeAdhocRequest(
                template_id=run.template_id,
                cv_s3_key=run.source_cv_s3_key,
                cv_filename=run.source_cv_filename or "resume.pdf",
                jd_text=run.jd_text,
                jd_filename=run.jd_filename,
            )
            _do_analyze_adhoc(data, db, run.actor_id, run=run)
        else:
            raise RuntimeError("ResumeRun has neither html_template_code nor template_id")
    except Exception as e:
        log.exception("Resume worker failed for run_id=%s", run_id)
        try:
            db.rollback()
            run = db.query(ResumeRun).filter(ResumeRun.id == run_id).first()
            if run and run.status not in ("succeeded", "failed"):
                run.status = "failed"
                run.error = str(e)[:2000]
                # In-app heads-up only (no email by design): the user may have
                # navigated away while the run was queued — "come back and retry".
                if run.actor_id:
                    try:
                        from app.services.notifications import notify
                        notify(
                            db, user_ids=[run.actor_id], actor_id=None,
                            kind="resume_run_failed",
                            title="Resume analysis failed",
                            body=(run.error or "Unknown error")[:200],
                            entity_type="resume_run", entity_id=run.id,
                            party_targets={"actor": [run.actor_id]},
                        )
                    except Exception:
                        log.exception("resume_run_failed notify failed")
                db.commit()
        except Exception:
            db.rollback()
    finally:
        db.close()
