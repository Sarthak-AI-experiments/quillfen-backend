"""The living sheet's two emails — and only two, by design.

Noise discipline is the rule that keeps a digest out of the spam folder of the
mind: the follow-up nudge sends only when non-empty, the Monday digest folds
stale-lead sweeps in rather than being a third email, and everything else
stays on the grid.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.bd_lead import CHANNELS, BdLead, BdLeadEvent
from app.models.user import User
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.notification_settings import effective_subject


def _opted_in(prefs: dict | None, kind: str) -> bool:
    if not isinstance(prefs, dict):
        return True
    k = prefs.get(kind)
    if not isinstance(k, dict):
        return True
    v = k.get("email")
    return True if not isinstance(v, bool) else v


def _grid_link() -> str:
    return f"{(get_settings().frontend_url or '').rstrip('/')}/admin/leads"


def send_followup_due_nudges(db: Session) -> dict:
    """One morning email per BD listing their due + overdue leads. Empty list,
    no email — a nudge that fires on nothing trains people to ignore it."""
    today = date.today()
    due = (db.query(BdLead)
             .filter(BdLead.deleted_at.is_(None),
                     BdLead.follow_up_on.isnot(None),
                     BdLead.follow_up_on <= today)
             .order_by(BdLead.follow_up_on).all())
    by_owner: dict[str, list[BdLead]] = {}
    for l in due:
        by_owner.setdefault(l.owner_id, []).append(l)
    users = {u.id: u for u in db.query(User).filter(User.id.in_(by_owner)).all()}

    sent = 0
    for owner_id, leads in by_owner.items():
        u = users.get(owner_id)
        if not u or not u.email or not u.active:
            continue
        if not _opted_in(u.notification_prefs, "lead_followup_due"):
            continue
        overdue = sum(1 for l in leads if l.follow_up_on < today)
        ctx = {"due": len(leads), "overdue": overdue}
        details = [(
            f"{l.name or '—'} — {l.company or '—'}",
            (f"was due {l.follow_up_on.strftime('%b %-d')}" if l.follow_up_on < today else "due today")
            + (f' · "{(l.remarks or "").strip()[:60]}"' if l.remarks else ""),
        ) for l in leads[:15]]
        html, text = render_notification(
            audience="internal",
            kind="lead_followup_due", db=db, template_context=ctx,
            heading=f"{len(leads)} lead follow-up{'s' if len(leads) != 1 else ''} waiting",
            lead="These leads are waiting on you today.",
            recipient_name=(u.name or "").split(" ")[0] or None,
            details=details,
            stat=(str(overdue or len(leads)), "overdue" if overdue else "due today"),
            tone="warning" if overdue else "info",
            badge="⏰", kind_label="Leads",
            cta_url=_grid_link(), cta_label="Open the sheet",
        )
        queue_email(
            db, kind="lead_followup_due", to_email=u.email,
            subject=effective_subject(db, "lead_followup_due", ctx,
                                      f"{len(leads)} lead follow-up{'s' if len(leads) != 1 else ''} due"),
            html=html, text=text, user_id=u.id,
            dedupe_key=f"lead-followup:{today.isoformat()}:{u.id}",
        )
        db.commit()
        sent += 1
    return {"recipients": sent, "leads_due": len(due)}


def send_weekly_digest(db: Session) -> dict:
    """Monday: the Summary tab, computed — per member, with the going-cold list
    folded in rather than mailed separately."""
    today = date.today()
    week_ago = datetime.now(timezone.utc) - timedelta(days=7)
    leads = db.query(BdLead).filter(BdLead.deleted_at.is_(None)).all()
    if not leads:
        return {"recipients": 0, "reason": "no leads"}

    # Connects this week come from the event stream — a cell flipped to
    # Connected is a touch, no one logged anything.
    connect_events = (db.query(BdLeadEvent.lead_id, BdLead.owner_id)
                        .join(BdLead, BdLead.id == BdLeadEvent.lead_id)
                        .filter(BdLeadEvent.field.in_(CHANNELS),
                                BdLeadEvent.new_value == "Connected",
                                BdLeadEvent.created_at >= week_ago).all())
    connects_by_owner: dict[str, int] = {}
    for _, owner_id in connect_events:
        connects_by_owner[owner_id] = connects_by_owner.get(owner_id, 0) + 1

    per: dict[str, dict] = {}
    for l in leads:
        m = per.setdefault(l.owner_id, {"total": 0, "added": 0, "due_week": 0, "cold": 0, "converted": 0})
        m["total"] += 1
        if l.converted_company_id:
            m["converted"] += 1
        if l.created_at and l.created_at.replace(tzinfo=timezone.utc) >= week_ago:
            m["added"] += 1
        if l.follow_up_on and today <= l.follow_up_on <= today + timedelta(days=7):
            m["due_week"] += 1
        if (not l.follow_up_on and l.updated_at
                and l.updated_at.replace(tzinfo=timezone.utc) < week_ago - timedelta(days=7)):
            m["cold"] += 1

    owners = {u.id: u for u in db.query(User).filter(User.id.in_(per)).all()}
    total = len(leads)
    added = sum(m["added"] for m in per.values())
    connects = sum(connects_by_owner.values())
    ctx = {"total": total, "added": added, "connects": connects}

    details = [(
        (owners[oid].name or "—") if oid in owners else "—",
        f"{m['added']} added · {connects_by_owner.get(oid, 0)} connects · {m['due_week']} due this week"
        + (f" · {m['converted']} converted" if m["converted"] else "")
        + (f" · {m['cold']} going cold" if m["cold"] else ""),
    ) for oid, m in sorted(per.items(), key=lambda kv: -kv[1]["total"])]

    # Recipients: everyone who owns leads, plus Administrator-profile users.
    from app.models.permission import Profile
    admins = (db.query(User).join(Profile, Profile.id == User.profile_id)
                .filter(User.active.is_(True), Profile.name == "Administrator").all())
    recipients = {u.id: u for u in owners.values() if u.active and u.email}
    for a in admins:
        if a.email:
            recipients[a.id] = a

    from app.auth.permissions import get_scope

    def _rows_for(u: User) -> list:
        """A recipient's digest shows only what they may see on the sheet:
        juniors their own line, managers their team, heads everything."""
        scope = get_scope(db, u.id, "leads", "view")
        if scope == "all":
            return details
        if scope in ("team", "department"):
            team = {u.id} | {r.id for r in db.query(User).filter(
                (User.manager_id == u.id) | (User.secondary_manager_id == u.id)).all()}
            names = {owners[oid].name for oid in per if oid in owners and oid in team}
            return [d for d in details if d[0] in names]
        me_name = owners[u.id].name if u.id in owners else u.name
        return [d for d in details if d[0] == me_name]

    sent = 0
    for u in recipients.values():
        if not _opted_in(u.notification_prefs, "lead_weekly_digest"):
            continue
        my_details = _rows_for(u)
        if not my_details:
            continue
        html, text = render_notification(
            audience="internal",
            kind="lead_weekly_digest", db=db, template_context=ctx,
            heading="Lead outreach last week",
            lead=f"{added} new lead{'s' if added != 1 else ''} added, {connects} connect{'s' if connects != 1 else ''} across the team.",
            recipient_name=(u.name or "").split(" ")[0] or None,
            details=my_details,
            stat=(str(connects), "connects"),
            tone="success" if connects else "info",
            badge="📈", kind_label="Leads",
            cta_url=_grid_link(), cta_label="Open the sheet",
        )
        queue_email(
            db, kind="lead_weekly_digest", to_email=u.email,
            subject=effective_subject(db, "lead_weekly_digest", ctx,
                                      f"Lead outreach — {total} leads, {connects} connects last week"),
            html=html, text=text, user_id=u.id,
            dedupe_key=f"lead-digest:{today.isoformat()}:{u.id}",
        )
        db.commit()
        sent += 1
    return {"recipients": sent, "total": total, "connects": connects}
