"""Celery setup. Beat schedule renews Gmail watches daily and refreshes calendar
watches before they expire. The Gmail Pub/Sub webhook also calls sync_gmail_for_user.
"""
from celery import Celery
from celery.schedules import crontab

from app.config import get_settings

import logging

_log = logging.getLogger(__name__)

settings = get_settings()

celery_app = Celery(
    "crm",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)
celery_app.conf.task_serializer = "json"
celery_app.conf.result_serializer = "json"
celery_app.conf.accept_content = ["json"]
celery_app.conf.timezone = "UTC"


@celery_app.task(name="sync_gmail_for_user")
def sync_gmail_for_user(user_id: str) -> int:
    from app.database import SessionLocal
    from app.services.gmail import sync_user_history
    db = SessionLocal()
    try:
        return sync_user_history(db, user_id)
    finally:
        db.close()


@celery_app.task(name="poll_vendor_inbound")
def poll_vendor_inbound_task() -> dict:
    """Drain SES's drop bucket of vendor replies. Every 2 minutes: a recruiter
    waiting on profiles shouldn't watch a slow queue, and the work is trivial
    when the bucket is empty."""
    from app.database import SessionLocal
    from app.services.vendor_inbound import poll_inbound
    db = SessionLocal()
    try:
        return poll_inbound(db)
    finally:
        db.close()


@celery_app.task(name="sync_calendar_for_user")
def sync_calendar_for_user(user_id: str) -> int:
    from app.database import SessionLocal
    from app.services.calendar import sync_user_calendar
    db = SessionLocal()
    try:
        return sync_user_calendar(db, user_id)
    finally:
        db.close()



@celery_app.task(name="renew_gmail_watches")
def renew_gmail_watches() -> int:
    """Re-issue Gmail watch for every connected user (watches expire after 7 days)."""
    from app.database import SessionLocal
    from app.models.google_credentials import GoogleCredentials
    from app.services.google import gmail_service
    from datetime import datetime, timezone
    db = SessionLocal()
    n = 0
    try:
        if not settings.google_pubsub_topic:
            return 0
        for row in db.query(GoogleCredentials).all():
            try:
                svc = gmail_service(db, row.user_id)
                resp = svc.users().watch(userId="me", body={
                    "topicName": settings.google_pubsub_topic,
                    "labelIds": ["INBOX"],
                }).execute()
                row.gmail_history_id = str(resp["historyId"])
                if "expiration" in resp:
                    row.gmail_watch_expires_at = datetime.fromtimestamp(int(resp["expiration"]) / 1000, tz=timezone.utc)
                db.commit()
                n += 1
            except Exception:
                continue
        return n
    finally:
        db.close()


@celery_app.task(name="send_bd_followup_nudges")
def send_bd_followup_nudges() -> dict:
    """Morning list of lead follow-ups due, per BD — only when non-empty."""
    from app.services.bd_lead_reports import send_followup_due_nudges as _run
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        return _run(db)
    finally:
        db.close()


@celery_app.task(name="send_bd_weekly_digest")
def send_bd_weekly_digest() -> dict:
    """Monday: the lead Summary tab, computed and mailed."""
    from app.services.bd_lead_reports import send_weekly_digest as _run
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        return _run(db)
    finally:
        db.close()


@celery_app.task(name="send_pending_task_nudges")
def send_pending_task_nudges() -> dict:
    from app.database import SessionLocal
    from app.services.task_reports import send_pending_task_nudges as _run
    db = SessionLocal()
    try:
        return _run(db)
    finally:
        db.close()


@celery_app.task(name="send_daily_task_report")
def send_daily_task_report() -> dict:
    from app.database import SessionLocal
    from app.services.task_reports import send_daily_task_report as _run
    db = SessionLocal()
    try:
        return _run(db)
    finally:
        db.close()


@celery_app.task(name="send_stale_lead_nudges")
def send_stale_lead_nudges() -> dict:
    from app.database import SessionLocal
    from app.services.lead_reports import send_stale_lead_nudges as _run
    db = SessionLocal()
    try:
        return _run(db)
    finally:
        db.close()


@celery_app.task(name="send_daily_lead_report")
def send_daily_lead_report() -> dict:
    from app.database import SessionLocal
    from app.services.lead_reports import send_daily_lead_report as _run
    db = SessionLocal()
    try:
        return _run(db)
    finally:
        db.close()


@celery_app.task(name="resurface_parked_leads")
def resurface_parked_leads_task() -> dict:
    """Daily: re-surface parked leads whose parked_until has elapsed (M1/AUT-04)."""
    from app.database import SessionLocal
    from app.services.parked_leads import resurface_parked_leads
    db = SessionLocal()
    try:
        return resurface_parked_leads(db)
    finally:
        db.close()


@celery_app.task(name="run_hourly_reminders")
def run_hourly_reminders_task() -> dict:
    """Hourly: due-task reminders, meeting T-1 prep, post-meeting summary nudges (M5)."""
    from app.database import SessionLocal
    from app.services.reminders import run_hourly_reminders
    db = SessionLocal()
    try:
        return run_hourly_reminders(db)
    finally:
        db.close()


@celery_app.task(name="run_stall_detection")
def run_stall_detection_task() -> dict:
    """Daily: amber-flag stalled deals and escalate 2x-SLA breaches to BD_HEAD (M4/AUT-08)."""
    from app.database import SessionLocal
    from app.services.pipeline import run_stall_detection
    db = SessionLocal()
    try:
        return run_stall_detection(db)
    finally:
        db.close()


@celery_app.task(name="send_account_hygiene_report")
def send_account_hygiene_report_task() -> dict:
    """Weekly: flag contacts/accounts missing designation/email or untouched 60+ days (M2)."""
    from app.database import SessionLocal
    from app.services.hygiene import send_hygiene_report
    db = SessionLocal()
    try:
        return send_hygiene_report(db)
    finally:
        db.close()




@celery_app.task(name="send_pending_leave_reminders")
def send_pending_leave_reminders_task() -> dict:
    from app.database import SessionLocal
    from app.services.leave_reminders import send_pending_leave_reminders
    db = SessionLocal()
    try:
        return send_pending_leave_reminders(db)
    finally:
        db.close()


@celery_app.task(name="lock_stale_timesheets")
def lock_stale_timesheets_task() -> dict:
    from app.database import SessionLocal
    from app.services.timesheet import lock_stale_timesheets
    db = SessionLocal()
    try:
        return lock_stale_timesheets(db)
    finally:
        db.close()


@celery_app.task(name="derive_attendance")
def derive_attendance_task() -> dict:
    """Nightly: recompute the open attendance window, nudge anyone whose
    provisionally-absent days just crossed a threshold, and claw back grants
    for anyone whose exit_date landed (idempotent)."""
    from app.database import SessionLocal
    from app.services.attendance import run_nightly
    from app.services.leave_ledger import reconcile_exit_reversals
    db = SessionLocal()
    try:
        out = run_nightly(db)
        out.update(reconcile_exit_reversals(db))
        from app.services.attendance_close import reconcile_closed_months
        out.update(reconcile_closed_months(db))
        return out
    finally:
        db.close()


@celery_app.task(name="presence_nightly")
def presence_nightly_task() -> dict:
    """Geofenced presence: purge crossings older than 13 months (GF-17) and
    refresh the last ~5 weeks of rollups, so a daily update written after the
    crossings still feeds GF-13's written-update rule. Evidence only — never
    touches attendance_days."""
    from datetime import timedelta
    from app.database import SessionLocal
    from app.services.attendance import _ist_today
    from app.services.presence import purge_expired_events, rebuild_presence_days
    db = SessionLocal()
    try:
        today = _ist_today()
        out = purge_expired_events(db)
        out.update(rebuild_presence_days(db, start=today - timedelta(days=35), end=today))
        return out
    finally:
        db.close()


@celery_app.task(name="send_resource_idle_digest")
def send_resource_idle_digest_task() -> dict:
    """Monday: sellable-but-idle + stalled-in-training, one digest or silence."""
    from app.database import SessionLocal
    from app.routers.resources import send_idle_digest
    db = SessionLocal()
    try:
        return send_idle_digest(db)
    finally:
        db.close()


@celery_app.task(name="leave_monthly_accrual")
def leave_monthly_accrual_task() -> dict:
    """1st of month: +quota/12 per eligible user per monthly-accrual paid
    leave type (join on/before the 7th; mid-month exits skip)."""
    from app.database import SessionLocal
    from app.services.leave_ledger import run_monthly_accrual
    db = SessionLocal()
    try:
        return run_monthly_accrual(db)
    finally:
        db.close()


@celery_app.task(name="generate_monthly_work_reports")
def generate_monthly_work_reports() -> dict:
    """Daily: last month's work reports exist for everyone, and the ones nobody
    has submitted yet pick up late timesheet / requirement edits. Idempotent —
    submitted and approved reports are never rewritten."""
    from app.database import SessionLocal
    from app.services.work_reports import run_scheduled
    db = SessionLocal()
    try:
        return run_scheduled(db)
    finally:
        db.close()


@celery_app.task(name="send_attendance_month_ready")
def send_attendance_month_ready_task() -> dict:
    """1st of month: tell HR last month's derived grid is ready to review."""
    from app.database import SessionLocal
    from app.services.attendance import send_month_ready
    db = SessionLocal()
    try:
        return send_month_ready(db)
    finally:
        db.close()


@celery_app.task(name="send_timesheet_submit_reminders")
def send_timesheet_submit_reminders_task() -> dict:
    from app.database import SessionLocal
    from app.services.timesheet_reminders import send_timesheet_submit_reminders
    db = SessionLocal()
    try:
        return send_timesheet_submit_reminders(db)
    finally:
        db.close()


@celery_app.task(name="send_vendor_paperwork_nudges")
def send_vendor_paperwork_nudges_task() -> dict:
    """The vendor paperwork nobody is looking at.

    One task rather than five beat entries: they share a population (vendor
    documents and deployments), they all run once a morning, and a single
    failure surfaces as one alert rather than five.
    """
    from app.database import SessionLocal
    from app.services import vendor_reminders as vr
    db = SessionLocal()
    out = {}
    try:
        for name, fn in (
            ("undelivered", vr.send_undelivered_agreement_alerts),
            ("review_due", vr.send_agreement_review_nudges),
            ("unreturned", vr.send_unreturned_agreement_nudges),
            ("rejected_stale", vr.send_rejected_agreement_nudges),
            ("deployment_ending", vr.send_deployment_ending_nudges),
            ("sow_missing", vr.send_missing_sow_nudges),
            ("checkin_due", vr.send_checkin_due_nudges),
        ):
            try:
                out[name] = fn(db)
            except Exception:
                # One broken query must not silence the other four.
                _log.exception("vendor reminder %s failed", name)
                db.rollback()
                out[name] = {"error": True}
        return out
    finally:
        db.close()


@celery_app.task(name="drain_email_outbox")
def drain_email_outbox_task() -> dict:
    from app.database import SessionLocal
    from app.services.email_outbox import drain_outbox
    db = SessionLocal()
    try:
        return drain_outbox(db)
    finally:
        db.close()


@celery_app.task(name="send_timesheet_review_escalations")
def send_timesheet_review_escalations_task() -> dict:
    from app.database import SessionLocal
    from app.services.timesheet_digests import send_timesheet_review_escalations
    db = SessionLocal()
    try:
        return send_timesheet_review_escalations(db)
    finally:
        db.close()


@celery_app.task(name="send_timesheet_manager_digests")
def send_timesheet_manager_digests_task() -> dict:
    from app.database import SessionLocal
    from app.services.timesheet_digests import send_timesheet_manager_digests
    db = SessionLocal()
    try:
        return send_timesheet_manager_digests(db)
    finally:
        db.close()


@celery_app.task(name="send_email_health_summary")
def send_email_health_summary_task() -> dict:
    from app.database import SessionLocal
    from app.services.email_outbox import send_email_health_summary
    db = SessionLocal()
    try:
        return send_email_health_summary(db)
    finally:
        db.close()


@celery_app.task(name="purge_email_outbox")
def purge_email_outbox_task() -> dict:
    from app.database import SessionLocal
    from app.services.email_outbox import purge_outbox
    db = SessionLocal()
    try:
        return purge_outbox(db)
    finally:
        db.close()


@celery_app.task(name="send_daily_update_nudges")
def send_daily_update_nudges_task() -> dict:
    from app.database import SessionLocal
    from app.services.timesheet_daily import send_daily_update_nudges
    db = SessionLocal()
    try:
        return send_daily_update_nudges(db)
    finally:
        db.close()


@celery_app.task(name="send_daily_updates_to_chat")
def send_daily_updates_to_chat_task() -> dict:
    from app.database import SessionLocal
    from app.services.timesheet_daily import send_daily_updates_to_chat
    db = SessionLocal()
    try:
        return send_daily_updates_to_chat(db)
    finally:
        db.close()


@celery_app.task(name="send_jd_stale_nudges")
def send_jd_stale_nudges_task() -> dict:
    from app.database import SessionLocal
    from app.services.jd_nudges import send_jd_stale_nudges
    db = SessionLocal()
    try:
        return send_jd_stale_nudges(db)
    finally:
        db.close()


@celery_app.task(name="send_jd_weekly_digest")
def send_jd_weekly_digest_task() -> dict:
    from app.database import SessionLocal
    from app.services.jd_nudges import send_jd_weekly_digest
    db = SessionLocal()
    try:
        return send_jd_weekly_digest(db)
    finally:
        db.close()


@celery_app.task(name="send_resume_weekly_usage")
def send_resume_weekly_usage_task() -> dict:
    from app.database import SessionLocal
    from app.services.resume_usage import send_resume_weekly_usage
    db = SessionLocal()
    try:
        return send_resume_weekly_usage(db)
    finally:
        db.close()


@celery_app.task(name="send_monthly_payroll_leave_digest")
def send_monthly_payroll_leave_digest_task() -> dict:
    """1st-of-month: email previous month's leave summary to payroll.

    Recipients are read from settings.payroll_report_recipients (comma-
    separated). Empty config short-circuits the task with a no-op result;
    the on-demand JSON/CSV endpoints continue to work either way.
    """
    from app.database import SessionLocal
    from app.services.leave_reports import send_monthly_digest

    recipients_csv = (settings.payroll_report_recipients or "").strip()
    recipients = [e.strip() for e in recipients_csv.split(",") if e.strip()]
    db = SessionLocal()
    try:
        return send_monthly_digest(db, recipients=recipients)
    finally:
        db.close()



@celery_app.task(name="expire_screening_invites")
def expire_screening_invites() -> dict:
    """Flip unopened, past-TTL screener invites to expired; mark sessions the
    candidate opened but abandoned (>24h stale in_progress) as abandoned."""
    from datetime import datetime, timedelta, timezone
    from app.database import SessionLocal
    from app.models.screening import ScreeningSession

    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        expired = (
            db.query(ScreeningSession)
            .filter(
                ScreeningSession.status == "invited",
                ScreeningSession.deleted_at.is_(None),
                ScreeningSession.invite_expires_at.isnot(None),
                ScreeningSession.invite_expires_at < now,
            ).all()
        )
        from app.services.screening import notify_screening, screen_context
        for sess in expired:
            sess.status = "expired"
            sess.invite_token_hash = None
            try:
                ctx = screen_context(db, sess)
                notify_screening(
                    db, sess, "ai_screen_invite_expired",
                    title=f"Invite expired: {ctx['candidate']}",
                    link_path="/admin/screener",
                    details=[("Invite sent", ctx["_ist"](sess.created_at)), ("Opened", "never")],
                    dedupe=f"ai-screen-expired:{sess.id}",
                )
            except Exception:
                pass
        stale = (
            db.query(ScreeningSession)
            .filter(
                ScreeningSession.status == "in_progress",
                ScreeningSession.deleted_at.is_(None),
                ScreeningSession.updated_at < now - timedelta(hours=24),
            ).all()
        )
        # A parked interview with real answers is scored, not thrown away —
        # a dropped call still yields a report (Satish 2026-09-02). Only a
        # session with nothing said becomes "abandoned".
        from app.models.screening import ScreeningTurn
        from app.services.screening import finalize_session
        scored = 0
        for sess in stale:
            answered = db.query(ScreeningTurn).filter(
                ScreeningTurn.session_id == sess.id, ScreeningTurn.answer_text.isnot(None),
                ScreeningTurn.answer_text != "").count()
            if answered:
                try:
                    finalize_session(db, sess)
                    sess.outcome_reason = ((sess.outcome_reason or "") + " " if sess.outcome_reason else "") + \
                        "Scored automatically — the candidate did not return within 24 hours."
                    sess.invite_token_hash = None
                    db.commit()
                    scored += 1
                    continue
                except Exception:
                    db.rollback()
                    sess = db.get(ScreeningSession, sess.id)
            sess.status = "abandoned"
            sess.outcome_reason = "Candidate did not return within 24 hours."
            sess.invite_token_hash = None
        db.commit()
        return {"expired": len(expired), "abandoned": len(stale) - scored, "scored": scored}
    finally:
        db.close()


@celery_app.task(name="screening_hold_revisits")
def screening_hold_revisits() -> dict:
    """A Hold with a revisit date returns to the recruiter's queue on that
    date: the filed report flips to needs_revision (which the list treats as
    awaiting) and keeps the hold reason so the recruiter sees why it is back."""
    from datetime import datetime, timezone
    from sqlalchemy.orm.attributes import flag_modified
    from app.database import SessionLocal
    from app.models.interview import InterviewReport, InterviewReportStep
    from app.models.screening import ScreeningSession
    db = SessionLocal()
    now = datetime.now(timezone.utc)
    flipped = 0
    try:
        rows = (
            db.query(InterviewReport)
            .join(ScreeningSession, ScreeningSession.interview_report_id == InterviewReport.id)
            .filter(InterviewReport.status == "approved", InterviewReport.recommendation == "hold",
                    InterviewReport.deleted_at.is_(None), ScreeningSession.deleted_at.is_(None))
            .all()
        )
        for ir in rows:
            cf = dict(ir.custom_fields or {})
            rv = cf.get("revisit_at")
            if not rv or cf.get("revisited"):
                continue
            try:
                due = datetime.fromisoformat(rv)
            except ValueError:
                continue
            if due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            if due > now:
                continue
            ir.status = "needs_revision"
            cf["revisited"] = True
            ir.custom_fields = cf
            flag_modified(ir, "custom_fields")
            db.add(InterviewReportStep(report_id=ir.id, step="revision_requested", actor_id=None,
                                       note=f"Hold revisit due — {cf.get('hold_reason') or 'no reason recorded'}"))
            flipped += 1
        db.commit()
    finally:
        db.close()
    return {"returned_to_queue": flipped}


@celery_app.task(name="screening_no_show_sweep")
def screening_no_show_sweep() -> dict:
    """Two minutes past a scheduled slot with nobody joined: tell the recruiter
    and their managers once. The session is left alone — the link stays valid
    until the invite expires, so a late candidate can still walk in."""
    from datetime import datetime, timedelta, timezone
    from app.database import SessionLocal
    from app.models.screening import ScreeningSession
    from app.services.screening import notify_screening, screen_context

    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        late = (
            db.query(ScreeningSession)
            .filter(
                ScreeningSession.status == "invited",
                ScreeningSession.deleted_at.is_(None),
                ScreeningSession.started_at.is_(None),
                ScreeningSession.scheduled_at.isnot(None),
                ScreeningSession.scheduled_at <= now - timedelta(minutes=2),
                ScreeningSession.scheduled_at >= now - timedelta(hours=6),   # bounded: old slots were handled
            ).all()
        )
        sent = 0
        for sess in late:
            try:
                ctx = screen_context(db, sess)
                at = sess.scheduled_at if sess.scheduled_at.tzinfo else sess.scheduled_at.replace(tzinfo=timezone.utc)
                minutes_late = int((now - at).total_seconds() // 60)
                n = notify_screening(
                    db, sess, "ai_screen_no_show",
                    title=f"Not joined yet: {ctx['candidate']} — {ctx['slot']}",
                    link_path="/admin/screener",
                    details=[("Scheduled", ctx["slot"]), ("Invite sent", ctx["_ist"](sess.created_at)),
                             ("Opened", ctx["_ist"](sess.invite_opened_at) if sess.invite_opened_at else "not yet"),
                             ("Link valid until", ctx["expires"] or "—")],
                    extra={"minutes_late": minutes_late},
                    dedupe=f"ai-screen-no-show:{sess.id}",
                )
                sent += 1 if n else 0
            except Exception:
                db.rollback()
        db.commit()
        return {"late": len(late), "notified": sent}
    finally:
        db.close()


@celery_app.task(name="sweep_screening_media")
def sweep_screening_media() -> dict:
    """Delete recorded candidate media past its retention date (sensitive
    personal data — must not accumulate). S3 object first, then the row."""
    from datetime import datetime, timezone
    from app.database import SessionLocal
    from app.models.screening import ScreeningMedia
    from app.services import s3 as s3svc

    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        due = (
            db.query(ScreeningMedia)
            .filter(
                ScreeningMedia.deleted_at.is_(None),
                ScreeningMedia.expires_at.isnot(None),
                ScreeningMedia.expires_at < now,
            )
            .limit(500).all()
        )
        removed = 0
        for m in due:
            try:
                s3svc.delete_object(m.s3_key)
            except Exception:
                # leave the row live so the next sweep retries the S3 delete
                continue
            m.deleted_at = now
            removed += 1
        db.commit()
        return {"deleted": removed, "due": len(due)}
    finally:
        db.close()



@celery_app.task(name="offers_daily_sweep")
def offers_daily_sweep() -> dict:
    """Issued offers past their validity date lapse and the creator is told.
    Nothing here emails a candidate — every candidate mail is a manual action
    from the offer drawer (Satish 2026-09-16)."""
    from datetime import date, datetime, timezone
    from app.database import SessionLocal
    from app.models.offer import Offer
    from app.models.candidate import Candidate
    from app.services.notifications import notify
    db = SessionLocal()
    today = date.today()
    lapsed = 0
    try:
        rows = db.query(Offer).filter(Offer.status == "generated", Offer.deleted_at.is_(None),
                                      Offer.validity_date < today).all()
        for o in rows:
            cand = db.get(Candidate, o.candidate_id)
            o.status = "expired"; o.decided_at = datetime.now(timezone.utc)
            o.decision_note = "Validity date passed without a response"
            if o.created_by_id:
                notify(db, user_ids=[o.created_by_id], actor_id=None, kind="offer_lapsed",
                       title=f"Offer lapsed: {cand.full_name if cand else 'candidate'} — {o.designation}",
                       body=f"Valid until {o.validity_date:%d %b %Y}; no response was recorded. Revise it to issue a fresh one.",
                       entity_type="offer", entity_id=o.id, also_email=True, email_link_path=f"/admin/offers?id={o.id}", bd_copy=False)
            lapsed += 1
        db.commit()
    finally:
        db.close()
    return {"lapsed": lapsed}


@celery_app.task(name="deployments_end_expired")
def deployments_end_expired() -> dict:
    """Active deployments whose billing end has passed become Ended, with the reason on the timeline.
    (Team 2026-09-16: expired SOW resources were missing from the Ended lens.) Anyone actually
    continuing gets an extension through the follow-on flow, which supersedes the old row anyway."""
    from datetime import date
    from app.database import SessionLocal
    from app.models.deployment import Deployment
    from app.services.activity import log as log_activity
    db = SessionLocal()
    n = 0
    try:
        rows = db.query(Deployment).filter(Deployment.status == "active", Deployment.deleted_at.is_(None),
                                           Deployment.billing_end.isnot(None), Deployment.billing_end < date.today()).all()
        for d in rows:
            d.status = "ended"
            log_activity(db, entity_type="deployment", entity_id=d.id, action="ended", actor_id=None,
                         payload={"reason": f"SOW ended {d.billing_end:%d %b %Y}", "auto": True})
            n += 1
        db.commit()
    finally:
        db.close()
    return {"ended": n}

celery_app.conf.beat_schedule = {
    "poll-vendor-inbound": {
        "task": "poll_vendor_inbound",
        "schedule": crontab(minute="*/2"),
    },
    "screening-no-show-sweep": {
        "task": "screening_no_show_sweep",
        "schedule": crontab(minute="*/2"),
    },
    "deployments-end-expired": {
        "task": "deployments_end_expired",
        "schedule": crontab(minute=50, hour=3),  # 09:20 IST
    },
    "offers-daily-sweep": {
        "task": "offers_daily_sweep",
        "schedule": crontab(minute=45, hour=3),  # 09:15 IST — lapse unanswered offers
    },
    "screening-hold-revisits": {
        "task": "screening_hold_revisits",
        "schedule": crontab(minute=30, hour=3),  # 09:00 IST, before the team starts
    },
    "expire-screening-invites-hourly": {
        "task": "expire_screening_invites",
        "schedule": crontab(minute=20),  # hourly at :20
    },
    "sweep-screening-media-daily": {
        "task": "sweep_screening_media",
        "schedule": crontab(hour=2, minute=30),  # 08:00 IST = 02:30 UTC
    },
    # 06:15 IST = 00:45 UTC — lock unsubmitted weeks older than the window
    "lock-stale-timesheets-daily": {
        "task": "lock_stale_timesheets",
        "schedule": crontab(hour=0, minute=45),
    },
    "renew-gmail-watches-daily": {
        "task": "renew_gmail_watches",
        "schedule": crontab(hour=3, minute=0),  # 03:00 UTC daily
    },
    # 09:00 IST = 03:30 UTC
    "send-task-pending-nudges-daily": {
        "task": "send_pending_task_nudges",
        "schedule": crontab(hour=3, minute=30),
    },
    # 09:30 IST = 04:00 UTC
    "send-vendor-paperwork-nudges": {
        "task": "send_vendor_paperwork_nudges",
        # 09:30 IST = 04:00 UTC — in the morning, before the day fills up.
        "schedule": crontab(hour=4, minute=0),
    },
    "send-daily-task-report": {
        "task": "send_daily_task_report",
        "schedule": crontab(hour=4, minute=0),
    },
    # 09:45 IST = 04:15 UTC — daily lead snapshot per owner
    "send-daily-lead-report": {
        "task": "send_daily_lead_report",
        "schedule": crontab(hour=4, minute=15),
    },
    # 09:05 IST — the living sheet's follow-ups due, per BD, only when non-empty
    "send-bd-followup-nudges": {
        "task": "send_bd_followup_nudges",
        "schedule": crontab(hour=3, minute=35),
    },
    # Monday 09:10 IST — the lead Summary tab, computed and mailed
    "send-bd-weekly-digest": {
        "task": "send_bd_weekly_digest",
        "schedule": crontab(hour=3, minute=40, day_of_week=1),
    },
    # 10:00 IST = 04:30 UTC — nudge owners about cold leads
    "send-stale-lead-nudges": {
        "task": "send_stale_lead_nudges",
        "schedule": crontab(hour=4, minute=30),
    },
    # 10:15 IST = 04:45 UTC — re-surface parked leads whose timer elapsed
    "resurface-parked-leads-daily": {
        "task": "resurface_parked_leads",
        "schedule": crontab(hour=4, minute=45),
    },
    # Top of every hour — due-task / meeting-prep / post-meeting reminders (M5)
    "run-hourly-reminders": {
        "task": "run_hourly_reminders",
        "schedule": crontab(minute=0),
    },
    # 10:30 IST = 05:00 UTC — stall detection on the pipeline (M4/AUT-08)
    "run-stall-detection-daily": {
        "task": "run_stall_detection",
        "schedule": crontab(hour=5, minute=0),
    },
    # Mondays 10:30 IST = 05:00 UTC — weekly account/contact hygiene report
    "send-account-hygiene-weekly": {
        "task": "send_account_hygiene_report",
        "schedule": crontab(day_of_week=1, hour=5, minute=0),
    },
    # Hourly check; each request gets at most one nudge per 24h window
    # (logic in send_pending_leave_reminders).
    "send-pending-leave-reminders": {
        "task": "send_pending_leave_reminders",
        "schedule": crontab(minute=15),
    },
    # 1st of every month at 02:30 UTC = 08:00 IST. Send previous month's
    # leave summary to the payroll alias. No-op when
    # RETIRED 2026-08-30 (Phase 3): the payroll email now goes out at Close
    # (attendance_close._email_export) — this 1st-of-month digest fired BEFORE
    # HR closed the month and would have sent payroll a second, wrong email.
    # Monday 10:30 IST = 05:00 UTC — nudge anyone who hasn't submitted last
    # week's timesheet (population: active members of active projects).
    "send-timesheet-submit-reminders": {
        "task": "send_timesheet_submit_reminders",
        "schedule": crontab(day_of_week=1, hour=5, minute=0),
    },
    # Every minute — send pending transactional emails with retry/backoff.
    "drain-email-outbox": {
        "task": "drain_email_outbox",
        "schedule": 60.0,
    },
    # Hourly — re-nudge approvers about submissions pending > 48h (once per 24h each).
    "send-timesheet-review-escalations": {
        "task": "send_timesheet_review_escalations",
        "schedule": crontab(minute=40),
    },
    # Monday 10:45 IST = 05:15 UTC — one digest per manager: pending reviews +
    # reports who never submitted last week.
    "send-timesheet-manager-digests": {
        "task": "send_timesheet_manager_digests",
        "schedule": crontab(day_of_week=1, hour=5, minute=15),
    },
    # Monday 11:30 IST = 06:00 UTC — weekly outbox health counts to the ops inbox.
    "send-email-health-summary": {
        "task": "send_email_health_summary",
        "schedule": crontab(day_of_week=1, hour=6, minute=0),
    },
    # 02:15 UTC nightly — outbox retention (sent/skipped > 90 days).
    "purge-email-outbox": {
        "task": "purge_email_outbox",
        "schedule": crontab(hour=2, minute=15),
    },
    # 18:30 IST = 13:00 UTC, weekdays — nudge anyone whose today has no note yet.
    "send-daily-update-nudges": {
        "task": "send_daily_update_nudges",
        "schedule": crontab(hour=13, minute=0, day_of_week="1-5"),
    },
    # 21:30 IST = 16:00 UTC nightly — derive attendance for the open window,
    # flag provisional absents that crossed the grace/pre-lock thresholds.
    "derive-attendance-nightly": {
        "task": "derive_attendance",
        "schedule": crontab(hour=16, minute=0),
    },
    # 22:00 IST = 16:30 UTC nightly — presence retention + rollup refresh (GF-17).
    "presence-nightly": {
        "task": "presence_nightly",
        "schedule": crontab(hour=16, minute=30),
    },
    # 09:00 IST = 03:30 UTC Mondays — the idle-bench digest (or silence).
    "send-resource-idle-digest": {
        "task": "send_resource_idle_digest",
        "schedule": crontab(hour=3, minute=30, day_of_week="1"),
    },
    # 07:30 IST = 02:00 UTC on the 1st — monthly PL accrual. (Spec said 00:30
    # IST; that is 19:00 UTC on the PREVIOUS day, which cron can't express as
    # "the 1st" — 07:30 IST keeps it comfortably before the 09:30 month-ready.)
    "leave-monthly-accrual": {
        "task": "leave_monthly_accrual",
        "schedule": crontab(hour=2, minute=0, day_of_month="1"),
    },
    # 09:30 IST = 04:00 UTC on the 1st — last month's grid is ready for HR.
    "attendance-month-ready": {
        "task": "send_attendance_month_ready",
        "schedule": crontab(hour=4, minute=0, day_of_month="1"),
    },
    # 19:30 IST = 14:00 UTC, weekdays — post today's updates to Google Chat
    # (no-op until GOOGLE_CHAT_WEBHOOK_URL is set).
    "send-daily-updates-to-chat": {
        "task": "send_daily_updates_to_chat",
        "schedule": crontab(hour=14, minute=0, day_of_week="1-5"),
    },
    # 10:00 IST = 04:30 UTC, weekdays — one aggregated email per recruiter
    # listing their open requirements with no activity for 7+ days.
    "send-jd-stale-nudges": {
        "task": "send_jd_stale_nudges",
        "schedule": crontab(hour=4, minute=30, day_of_week="1-5"),
    },
    # 09:45 IST = 04:15 UTC, Mondays — requirements standup digest.
    "send-jd-weekly-digest": {
        "task": "send_jd_weekly_digest",
        "schedule": crontab(hour=4, minute=15, day_of_week="1"),
    },
    # 09:50 IST = 04:20 UTC, Mondays — analyser usage digest to admins.
    "send-resume-weekly-usage": {
        "task": "send_resume_weekly_usage",
        "schedule": crontab(hour=4, minute=20, day_of_week="1"),
    },
    # 10:05 IST = 04:35 UTC, daily — last month's work reports: created on the
    # 1st (after the 09:30 month-ready), then kept current until submitted.
    "generate-monthly-work-reports": {
        "task": "generate_monthly_work_reports",
        "schedule": crontab(hour=4, minute=35),
    },
}
