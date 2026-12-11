"""Daily lead emails: stale-lead nudges to owners and a delegated-leads
summary for managers. Mirrors the structure of task_reports.py.

Sender opt-out: respects users.notification_prefs[<kind>]["email"]. Kinds used
here are `lead_stale_nudge` and `lead_daily_report`.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from html import escape

from sqlalchemy.orm import Session

from app.config import get_settings
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.notification_settings import effective_subject
from app.services.report_emails import severity_tone
from app.models.lead import Lead
from app.models.user import User


log = logging.getLogger(__name__)

# Active (non-terminal) lead states vs terminal ones, in funnel order.
OPEN_STATUSES = ("NEW", "QUALIFIED", "CONTACTED", "IN_FOLLOW_UP", "ENGAGED",
                 "MEETING_SCHEDULED", "PARKED")
TERMINAL_STATUSES = ("CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED")
STALE_DAYS_DEFAULT = 7


def _user_opted_in(prefs: dict | None, kind: str) -> bool:
    if not isinstance(prefs, dict):
        return True
    k = prefs.get(kind)
    if not isinstance(k, dict):
        return True
    v = k.get("email")
    return True if not isinstance(v, bool) else v


def _lead_link(lead_id: str) -> str:
    fe = get_settings().frontend_url.rstrip("/")
    return f"{fe}/admin/leads?id={lead_id}"


def _report_link(owner_id: str | None = None) -> str:
    fe = get_settings().frontend_url.rstrip("/")
    if owner_id:
        return f"{fe}/admin/lead-reports?owner={owner_id}"
    return f"{fe}/admin/lead-reports"


def send_stale_lead_nudges(db: Session, *, stale_days: int = STALE_DAYS_DEFAULT) -> dict:
    """Email each owner once per day, listing their stale open leads.

    A lead is "stale" if its status is in OPEN_STATUSES and updated_at is older
    than `stale_days`. Terminal leads (converted/disqualified) are excluded.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=stale_days)
    rows = (
        db.query(Lead)
        .filter(Lead.deleted_at.is_(None))
        .filter(Lead.state.in_(OPEN_STATUSES))
        .filter(Lead.updated_at < cutoff)
        .filter(Lead.owner_id.isnot(None))
        .all()
    )

    by_owner: dict[str, list[Lead]] = {}
    for l in rows:
        by_owner.setdefault(l.owner_id, []).append(l)

    if not by_owner:
        return {"recipients": 0, "leads": 0}

    users = {
        u.id: u
        for u in db.query(User)
        .filter(User.id.in_(by_owner.keys()), User.active.is_(True))
        .all()
    }

    sent = 0
    total_leads = 0
    for owner_id, leads in by_owner.items():
        user = users.get(owner_id)
        if not user or not user.email:
            continue
        if not _user_opted_in(user.notification_prefs, "lead_stale_nudge"):
            continue

        leads.sort(key=lambda l: l.updated_at)

        items_html = []
        items_text = []
        for l in leads:
            age_days = (datetime.now(timezone.utc) - l.updated_at).days
            link = _lead_link(l.id)
            items_html.append(
                f'<li style="margin:6px 0;">'
                f'<a href="{escape(link)}">{escape(l.full_name)}</a> '
                f'<span style="color:#666;">— {escape(l.state)} · '
                f'no activity for {age_days}d</span>'
                f'</li>'
            )
            items_text.append(
                f"- {l.full_name} ({l.state}, {age_days}d cold) {link}"
            )

        subject = (
            f"{len(leads)} lead{'s' if len(leads) != 1 else ''} need a follow-up"
        )
        html, text = render_notification(
            audience="internal",
            kind="lead_stale_nudge", db=db,
            template_context={"count": len(leads), "stale_days": stale_days},
            heading=subject,
            recipient_name=(user.name or "").strip().split(" ")[0] or None,
            lead=f"These leads haven't moved in {stale_days}+ days. Time for a nudge?",
            details=[(l.full_name, f"{l.state} · {(datetime.now(timezone.utc).date() - l.updated_at.date()).days}d cold")
                     for l in leads[:20]],
            stat=(str(len(leads)), "leads to chase"),
            tone=severity_tone(len(leads), warn_at=1, danger_at=10),
            badge="🌡️",
            preheader=f"{len(leads)} lead(s) cold for {stale_days}+ days",
            cta_url=_report_link(),
            cta_label="Open lead reports",
        )

        queue_email(
            db, kind="lead_stale_nudge", to_email=user.email, subject=effective_subject(db, "lead_stale_nudge", {"count": len(leads), "stale_days": stale_days}, subject),
            html=html, text=text, user_id=user.id,
            dedupe_key=f"lead-stale:{datetime.now(timezone.utc).date().isoformat()}:{user.id}",
        )
        db.commit()
        sent += 1
        total_leads += len(leads)

    return {"recipients": sent, "leads": total_leads}


def send_daily_lead_report(db: Session) -> dict:
    """One summary email per user who owns leads, broken down by status."""
    rows = (
        db.query(Lead)
        .filter(Lead.deleted_at.is_(None))
        .filter(Lead.owner_id.isnot(None))
        .all()
    )

    by_owner: dict[str, list[Lead]] = {}
    for l in rows:
        by_owner.setdefault(l.owner_id, []).append(l)

    if not by_owner:
        return {"recipients": 0, "leads": 0}

    users = {u.id: u for u in db.query(User).filter(User.id.in_(by_owner.keys())).all()}

    sent = 0
    total_leads = 0
    for owner_id, leads in by_owner.items():
        user = users.get(owner_id)
        if not user or not user.active or not user.email:
            continue
        if not _user_opted_in(user.notification_prefs, "lead_daily_report"):
            continue

        # Bucket by status.
        buckets: dict[str, int] = {}
        for l in leads:
            buckets[l.state] = buckets.get(l.state, 0) + 1

        open_count = sum(buckets.get(s, 0) for s in OPEN_STATUSES)
        if open_count == 0:
            # Nothing actionable — skip the digest entirely.
            continue

        subject = f"Daily lead summary: {open_count} open"
        html, text = render_notification(
            audience="internal",
            heading="Your lead snapshot",
            recipient_name=(user.name or "").strip().split(" ")[0] or None,
            details=[
                (s.replace("_", " ").title(), str(buckets[s]))
                for s in (*OPEN_STATUSES, *TERMINAL_STATUSES) if buckets.get(s)
            ],
            stat=(str(open_count), "open leads"),
            tone="info",
            badge="📈",
            preheader=f"{open_count} open today",
            cta_url=_report_link(owner_id),
            cta_label="Open your lead report",
        )

        queue_email(
            db, kind="lead_daily_report", to_email=user.email, subject=subject,
            html=html, text=text, user_id=user.id,
            dedupe_key=f"lead-daily:{datetime.now(timezone.utc).date().isoformat()}:{user.id}",
        )
        db.commit()
        sent += 1
        total_leads += open_count

    return {"recipients": sent, "leads": total_leads}
