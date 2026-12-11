"""Email outbox: queue + drain (Notification Rails, phase 1).

`queue_email` inserts a pending row (idempotent when a dedupe_key is given).
`drain_outbox` — run by Celery beat every minute — sends pending rows via SES
with retry/backoff, honouring two guards:

- EMAIL_ENABLED=false  → rows are marked `skipped` (kill switch).
- EMAIL_ALLOWLIST=a,b  → only these addresses deliver; everything else is
  `skipped`. Set in every non-production environment so a local backend
  pointed at the production database cannot email real employees.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from sqlalchemy import func as sa_func

from app.config import get_settings
from app.models.email_outbox import EmailOutbox
from app.models.email_suppression import EmailSuppression
from app.services.unsubscribe import unsubscribe_url
from app.services.email import send_email
from app.services.email_templates import render_notification


log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3

# Daily digests go out at 03:00 UTC = 08:30 IST.
DIGEST_HOUR_UTC = 3


def _next_digest_run() -> datetime:
    now = datetime.now(timezone.utc)
    run = now.replace(hour=DIGEST_HOUR_UTC, minute=0, second=0, microsecond=0)
    if run <= now:
        run += timedelta(days=1)
    return run

# Kinds whose due rows are coalesced into ONE summary email per recipient at
# drain time: (plural phrase for the subject, CTA label, CTA path).
BATCHABLE_KINDS: dict[str, tuple[str, str, str]] = {
    "timesheet_pending": ("timesheets waiting for your review", "Review timesheets", "/admin/timesheets/team"),
    "timesheet_feedback_request": ("timesheets awaiting your private feedback", "Add feedback", "/admin/timesheets/team"),
}


def queue_email(
    db: Session,
    *,
    kind: str,
    to_email: str,
    subject: str,
    html: str,
    text: str | None = None,
    user_id: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    dedupe_key: str | None = None,
    delay_minutes: int = 0,
    reply_to: str | None = None,
    cc: list[str] | None = None,
    digest: bool = False,
    audience: str = "internal",
    from_name: str | None = None,
    from_email: str | None = None,
    # [{name, s3_key, content_type}] — fetched from S3 by the drain at send
    # time, so a large file never sits inside a retried row.
    attachments: list[dict] | None = None,
) -> bool:
    """Insert one pending outbox row. Returns False (and inserts nothing) when
    a row with the same dedupe_key already exists. Caller commits."""
    if dedupe_key:
        # SessionLocal runs autoflush=False, so flush first — otherwise a row
        # queued earlier in this same (uncommitted) transaction is invisible
        # to the query and the duplicate only dies at the unique constraint.
        db.flush()
        exists = db.query(EmailOutbox.id).filter(EmailOutbox.dedupe_key == dedupe_key).first()
        if exists:
            return False
    extra: dict = {}
    if digest:
        # Held for the recipient's daily-digest preference; coalesced into one
        # morning email by the drain.
        extra["is_digest"] = True
        extra["scheduled_at"] = _next_digest_run()
    elif delay_minutes:
        # Batch window: rows held back briefly so the drain can coalesce
        # same-kind mail for one recipient into a single summary email.
        extra["scheduled_at"] = datetime.now(timezone.utc) + timedelta(minutes=delay_minutes)
    db.add(EmailOutbox(
        kind=kind, recipient=to_email, recipient_user_id=user_id,
        subject=subject, html_body=html, text_body=text, reply_to=reply_to,
        cc=",".join(cc) if cc else None,
        audience=audience, attachments=attachments or None,
        from_name=from_name, from_email=from_email,
        entity_type=entity_type, entity_id=entity_id, dedupe_key=dedupe_key,
        **extra,
    ))
    return True


def _load_attachments(row: EmailOutbox) -> list[tuple[str, bytes, str]] | None:
    """Fetch a queued row's attachments from S3.

    One missing file among several sends without it rather than failing the
    whole mail. But when attachments were declared and NONE could be loaded,
    raise so the row retries: an agreement email whose entire point is its
    attachment must not go out saying "attached is our NDA" with nothing on
    it. A transient S3 read error becomes a retry, not an embarrassment.
    """
    refs = row.attachments or []
    if not refs:
        return None
    from app.services import s3 as s3svc
    out: list[tuple[str, bytes, str]] = []
    for ref in refs:
        try:
            blob = s3svc.get_object_bytes(ref["s3_key"])
            out.append((ref.get("name") or "attachment", blob,
                        ref.get("content_type") or "application/octet-stream"))
        except Exception:
            log.warning("outbox attachment missing: %s", ref.get("s3_key"), exc_info=True)
    if not out:
        raise RuntimeError("declared attachments could not be loaded from S3")
    return out


def _recipient_name(db: Session, user_id: str | None) -> str | None:
    """First name for the greeting. The outbox knows the user id; without this
    the digest and batch summary open with a bare "Hi there,"."""
    if not user_id:
        return None
    from app.models.user import User
    name = db.query(User.name).filter(User.id == user_id).scalar()
    return (name or "").strip().split(" ")[0] or None


def drain_outbox(db: Session, limit: int = 50) -> dict:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    rows = (
        db.query(EmailOutbox)
        .filter(EmailOutbox.status == "pending", EmailOutbox.scheduled_at <= now)
        .order_by(EmailOutbox.created_at)
        .limit(limit)
        .with_for_update(skip_locked=True)  # overlapping drains never double-send
        .all()
    )
    allow = {a.strip().lower() for a in settings.email_allowlist.split(",") if a.strip()}
    recipients = {r.recipient.lower() for r in rows}
    suppressed_set: set[str] = set()
    if recipients:
        suppressed_set = {
            s[0].lower()
            for s in db.query(EmailSuppression.email)
            .filter(EmailSuppression.email.in_(list(recipients)))
            .all()
        }

    sent = failed = skipped = retried = batched = suppressed = 0

    def _guard(recipient: str) -> tuple[str, str] | None:
        """Returns (status, reason) when this recipient must not be sent to."""
        if not settings.email_enabled:
            return ("skipped", "EMAIL_ENABLED=false")
        if allow and recipient.lower() not in allow:
            return ("skipped", "recipient not in EMAIL_ALLOWLIST")
        if recipient.lower() in suppressed_set:
            return ("suppressed", "address on the bounce/complaint suppression list")
        return None

    def _mark_sent(r: EmailOutbox, mid: str | None) -> None:
        nonlocal sent
        r.status = "sent"
        r.ses_message_id = mid
        r.sent_at = datetime.now(timezone.utc)
        sent += 1

    def _mark_failed(r: EmailOutbox, e: Exception) -> None:
        nonlocal failed, retried
        r.attempts += 1
        r.last_error = str(e)[:1000]
        if r.attempts >= MAX_ATTEMPTS:
            r.status = "failed"
            failed += 1
            log.error("email permanently failed to=%s kind=%s err=%s", r.recipient, r.kind, e)
        else:
            # 2, 4 minutes — transient SES hiccups clear quickly.
            r.scheduled_at = now + timedelta(minutes=2 ** r.attempts)
            retried += 1

    # Split due rows three ways: per-user daily digests coalesce per recipient
    # across kinds; batchable kinds coalesce per (recipient, kind); the rest
    # send one-by-one.
    digest_groups: dict[str, list[EmailOutbox]] = {}
    groups: dict[tuple[str, str], list[EmailOutbox]] = {}
    singles: list[EmailOutbox] = []
    for r in rows:
        if r.is_digest:
            digest_groups.setdefault(r.recipient, []).append(r)
        elif r.kind in BATCHABLE_KINDS:
            groups.setdefault((r.recipient, r.kind), []).append(r)
        else:
            singles.append(r)

    def _apply_guard(r: EmailOutbox, guard: tuple[str, str]) -> None:
        nonlocal skipped, suppressed
        r.status, r.last_error = guard
        if guard[0] == "suppressed":
            suppressed += 1
        else:
            skipped += 1

    for r in singles:
        guard = _guard(r.recipient)
        if guard:
            _apply_guard(r, guard)
            continue
        try:
            mid = send_email(
                to=r.recipient, subject=r.subject,
                html=r.html_body, text=r.text_body,
                reply_to=r.reply_to,
                cc=[a for a in (r.cc or "").split(",") if a] or None,
                from_name=r.from_name, from_email=r.from_email,
                attachments=_load_attachments(r),
                admin_bcc=False,  # BD copies are their own outbox rows
                # External mail carries one-click unsubscribe; colleagues use
                # Settings instead (Satish, 2026-08-29).
                unsubscribe_url=(
                    unsubscribe_url(r.recipient)
                    if r.audience in ("vendor", "candidate", "prospect") else None
                ),
            )
            _mark_sent(r, mid)
        except Exception as e:
            _mark_failed(r, e)

    for (recipient, kind), grp in groups.items():
        guard = _guard(recipient)
        if guard:
            for r in grp:
                _apply_guard(r, guard)
            continue
        if len(grp) == 1:
            r = grp[0]
            try:
                mid = send_email(to=r.recipient, subject=r.subject, html=r.html_body, text=r.text_body, admin_bcc=False)
                _mark_sent(r, mid)
            except Exception as e:
                _mark_failed(r, e)
            continue
        # Several of the same kind came due together — one summary email.
        phrase, cta_label, link_path = BATCHABLE_KINDS[kind]
        subject = f"{len(grp)} {phrase}"
        fe = settings.frontend_url.rstrip("/")
        html, text = render_notification(
            heading=subject,
            lead="Here's what came in:",
            details=[(str(i + 1), r.subject) for i, r in enumerate(grp)],
            cta_url=f"{fe}{link_path}",
            cta_label=cta_label,
            recipient_name=_recipient_name(db, grp[0].recipient_user_id),
            preheader=subject,
            prefs_url=f"{fe}/admin/settings/notifications",
            tone="info", badge="📥", kind_label="Batched updates",
            stat=(str(len(grp)), "updates in this email"),
        )
        try:
            mid = send_email(to=recipient, subject=subject, html=html, text=text, admin_bcc=False)
            for r in grp:
                _mark_sent(r, mid)
            batched += 1
        except Exception as e:
            for r in grp:
                _mark_failed(r, e)

    # Per-user daily digests: one morning email per recipient, all kinds.
    for recipient, grp in digest_groups.items():
        guard = _guard(recipient)
        if guard:
            for r in grp:
                _apply_guard(r, guard)
            continue
        fe = settings.frontend_url.rstrip("/")
        subject = f"Your Acme digest — {len(grp)} update{'s' if len(grp) != 1 else ''}"
        html, text = render_notification(
            heading=subject,
            lead="Everything that queued for you since your last digest:",
            details=[(str(i + 1), r.subject) for i, r in enumerate(grp)],
            cta_url=f"{fe}/admin",
            cta_label="Open Acme",
            recipient_name=_recipient_name(db, grp[0].recipient_user_id),
            preheader=", ".join(r.subject for r in grp[:3]),
            prefs_url=f"{fe}/admin/settings/notifications",
            tone="info", badge="📬", kind_label="Daily digest",
            stat=(str(len(grp)), "updates today"),
        )
        try:
            mid = send_email(to=recipient, subject=subject, html=html, text=text, admin_bcc=False)
            for r in grp:
                _mark_sent(r, mid)
        except Exception as e:
            for r in grp:
                _mark_failed(r, e)

    if rows:
        db.commit()
    return {
        "picked": len(rows), "sent": sent, "failed": failed,
        "skipped": skipped, "suppressed": suppressed,
        "retried": retried, "batched": batched,
    }


RETENTION_DAYS = 90


def purge_outbox(db: Session) -> dict:
    """Nightly retention: drop sent/skipped rows older than RETENTION_DAYS.
    Failed and suppressed rows are kept — they're the interesting ones."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    n = (
        db.query(EmailOutbox)
        .filter(EmailOutbox.status.in_(["sent", "skipped"]), EmailOutbox.created_at < cutoff)
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"purged": n}


def send_email_health_summary(db: Session) -> dict:
    """Weekly one-liner to the ops inbox: outbox counts by kind/status for the
    last 7 days, with failures called out. Derived entirely from the outbox."""
    settings = get_settings()
    bd = (settings.bd_notify_email or "").strip()
    if not bd:
        return {"skipped": "BD_NOTIFY_EMAIL unset"}
    since = datetime.now(timezone.utc) - timedelta(days=7)
    rows = (
        db.query(EmailOutbox.kind, EmailOutbox.status, sa_func.count())
        .filter(EmailOutbox.created_at >= since)
        .group_by(EmailOutbox.kind, EmailOutbox.status)
        .order_by(EmailOutbox.kind, EmailOutbox.status)
        .all()
    )
    if not rows:
        return {"skipped": "no email traffic in the last 7 days"}
    totals: dict[str, int] = {}
    for _, status, n in rows:
        totals[status] = totals.get(status, 0) + n
    failed = totals.get("failed", 0)
    # Resume Analyser failure spike — an LLM/provider outage shows up here
    # before anyone checks the Usage page.
    from app.models.resume import ResumeRun
    resume_failed = (
        db.query(ResumeRun)
        .filter(ResumeRun.created_at >= since, ResumeRun.status == "failed")
        .count()
    )
    heading = (
        f"Email health — last 7 days: {totals.get('sent', 0)} sent"
        + (f", {failed} FAILED" if failed else ", no failures")
        + (f" · analyser: {resume_failed} failed runs" if resume_failed >= 10 else "")
    )
    details = [(f"{kind} · {status}", str(n)) for kind, status, n in rows[:40]]
    html, text = render_notification(
        heading=heading,
        lead="Counts from the email outbox (kind · status)." + (" Investigate the failed rows." if failed else ""),
        details=details,
    )
    queue_email(
        db, kind="email_health_summary", to_email=bd, subject=heading,
        html=html, text=text,
        dedupe_key=f"email-health:{datetime.now(timezone.utc).date().isoformat()}",
    )
    db.commit()
    return {"queued": True, "totals": totals}
