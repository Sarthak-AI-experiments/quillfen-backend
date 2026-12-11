"""Chasing the vendor paperwork nobody is looking at.

Everything here shares one shape: find the thing that has been sitting too
long, and tell the person who can move it. The intervals are the product owner's
(2026-08-29) and each one is a judgement about annoyance versus risk, so they
are named constants rather than scattered literals.

Reminders are `bd_copy=False` throughout — BD monitors real events, and a
nudge is not an event. They are also deduped on the DAY, so a job that runs
daily nudges once per threshold rather than once per run.
"""
import logging
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.company import Company
from app.models.deployment import Deployment
from app.models.document import Document
from app.models.user import User
from app.services.notifications import notify

log = logging.getLogger(__name__)

# A returned document waiting on us. The vendor thinks they are finished, so
# this is short: a nudge at 2 days, the manager at 5.
REVIEW_NUDGE_DAYS = 2
REVIEW_ESCALATE_DAYS = 5

# An agreement out with a vendor. Their legal team genuinely takes weeks, so
# these are patient — but the last one matters most: the reply token dies at
# 21 days (AGREEMENT_TTL_DAYS) and a reply after that is discarded silently.
UNRETURNED_NUDGE_DAYS = (7, 14)
UNRETURNED_EXPIRY_DAYS = 21

# A deployment's billing_end IS the SOW expiry, and an extension needs a fresh
# SOW, so the conversation starts a month out and gets louder.
DEPLOYMENT_END_DAYS = (30, 15, 7, 1)

_LABEL = {"nda": "NDA", "msa": "MSA"}


def _audience(db: Session, user_id: Optional[str]) -> List[str]:
    """One person plus their managers, filtered to accounts that still work."""
    ids = [user_id] if user_id else []
    if user_id:
        mgr = (
            db.query(User.manager_id, User.secondary_manager_id)
            .filter(User.id == user_id)
            .first()
        )
        if mgr:
            ids += [m for m in mgr if m]
    if not ids:
        return []
    return [
        u.id for u in db.query(User.id)
        .filter(User.id.in_([i for i in ids if i]), User.active.is_(True))
        .all()
    ]


def send_agreement_review_nudges(db: Session) -> dict:
    """Documents a vendor returned that nobody has confirmed.

    This queue only exists because an arriving document is no longer assumed
    to be signed. That was the right call, but it means an unattended queue
    now sits between a vendor finishing and the app agreeing they have.
    """
    today = date.today()
    now = datetime.now(timezone.utc)
    rows = (
        db.query(Document)
        .filter(
            Document.entity_type == "company",
            Document.doc_type.in_(("nda", "msa")),
            Document.status == "pending_review",
            Document.deleted_at.is_(None),
            Document.created_at < now - timedelta(days=REVIEW_NUDGE_DAYS),
        )
        .all()
    )
    sent = 0
    for d in rows:
        vendor = db.query(Company).filter(Company.id == d.entity_id).first()
        if not vendor or vendor.deleted_at:
            continue
        waiting = (now - d.created_at).days
        # Whoever sent it; the escalation adds their manager, which _audience
        # already includes, so the difference is who we address it to.
        sender = (
            db.query(Document.uploaded_by)
            .filter(
                Document.entity_type == "company", Document.entity_id == vendor.id,
                Document.doc_type == d.doc_type, Document.status == "sent",
                Document.deleted_at.is_(None), Document.uploaded_by.isnot(None),
            )
            .order_by(Document.created_at.desc())
            .first()
        )
        targets = _audience(db, sender[0] if sender else None)
        if not targets:
            continue
        label = _LABEL[d.doc_type]
        escalated = waiting >= REVIEW_ESCALATE_DAYS
        notify(
            db, user_ids=targets, actor_id=None,
            kind="vendor_agreement_review_due",
            title=(
                f"{vendor.name}'s {label} has been waiting {waiting} days"
                if escalated else
                f"{vendor.name}'s {label} still needs checking"
            ),
            entity_type="company", entity_id=vendor.id,
            also_email=True, email_link_path="/admin/vendors",
            party_targets={"recruiter": targets},
            email_context={
                "vendor_name": vendor.name, "agreement": label, "days": waiting,
            },
            bd_copy=False,
            # Per document per day: a daily job must not re-mail the same
            # pending item every morning with a different word count.
            email_dedupe_key=f"agreement-review:{d.id}:{today.isoformat()}",
            in_app_dedupe_window_hours=20,
        )
        sent += 1
    db.commit()
    log.info("agreement review nudges: %s of %s pending", sent, len(rows))
    return {"nudged": sent, "pending": len(rows)}


def _undelivered_doc_ids(db: Session) -> set:
    """Sent-agreement Documents whose email terminally failed at the drain.

    The outbox row carries the Document's id in its dedupe_key
    ("agreement-send:<doc_id>"), written at send time for exactly this join.
    """
    from app.models.email_outbox import EmailOutbox

    rows = (
        db.query(EmailOutbox.dedupe_key)
        .filter(
            EmailOutbox.kind == "vendor_agreement_send",
            EmailOutbox.status.in_(("failed", "suppressed", "skipped")),
            EmailOutbox.dedupe_key.like("agreement-send:%"),
        )
        .all()
    )
    return {r[0].split(":", 1)[1] for r in rows}


def send_undelivered_agreement_alerts(db: Session) -> dict:
    """Agreements whose email never actually reached the vendor.

    The send is queued, so the record says "sent" the moment the recruiter
    clicks — but the drain can terminally refuse it: the vendor unsubscribed
    (suppression), delivery failed after retries, or the allowlist blocked it.
    Without this, that record stands forever and the day-7 reminder chases the
    vendor for an email they never received.
    """
    undelivered = _undelivered_doc_ids(db)
    if not undelivered:
        return {"alerted": 0}
    docs = (
        db.query(Document)
        .filter(Document.id.in_(undelivered), Document.deleted_at.is_(None))
        .all()
    )
    sent = 0
    for d in docs:
        vendor = db.query(Company).filter(Company.id == d.entity_id).first()
        if not vendor or vendor.deleted_at:
            continue
        targets = _audience(db, d.uploaded_by)
        if not targets:
            continue
        label = _LABEL.get(d.doc_type, d.doc_type)
        notify(
            db, user_ids=targets, actor_id=None,
            kind="vendor_agreement_problem",
            title=f"{vendor.name}'s {label} was never delivered",
            body=(
                "The email could not be sent — they may have unsubscribed, or "
                "delivery failed. They have NOT received it; use another "
                "channel or upload a signed copy by hand."
            ),
            entity_type="company", entity_id=vendor.id,
            also_email=True, email_link_path="/admin/vendors",
            party_targets={"recruiter": targets},
            email_context={"vendor_name": vendor.name, "agreement": label},
            # Once per failed send, ever — the key has no date on purpose.
            email_dedupe_key=f"agreement-undelivered:{d.id}",
            in_app_dedupe_window_hours=24 * 30,
        )
        sent += 1
    db.commit()
    log.info("undelivered agreement alerts: %s of %s", sent, len(docs))
    return {"alerted": sent, "undelivered": len(docs)}


def send_unreturned_agreement_nudges(db: Session) -> dict:
    """Agreements emailed to a vendor that never came back.

    The 21-day message is the one that earns this job: after that the reply
    token is dead, so a vendor replying to the original email has it silently
    discarded. Nobody finds out unless someone is told to resend.
    """
    today = date.today()
    now = datetime.now(timezone.utc)
    thresholds = sorted(set(UNRETURNED_NUDGE_DAYS) | {UNRETURNED_EXPIRY_DAYS})
    oldest = max(thresholds)

    rows = (
        db.query(Document)
        .filter(
            Document.entity_type == "company",
            Document.doc_type.in_(("nda", "msa")),
            Document.status == "sent",
            Document.deleted_at.is_(None),
            Document.sent_at.isnot(None),
            Document.sent_at > now - timedelta(days=oldest + 2),
        )
        .all()
    )
    # A document whose email terminally failed at the drain must not be
    # chased as "the vendor hasn't replied" — they never received it. The
    # undelivered alert covers those.
    undelivered = _undelivered_doc_ids(db)

    sent = 0
    for d in rows:
        if d.id in undelivered:
            continue
        age = (now - d.sent_at).days
        # Only on the day a threshold is crossed, so a vendor who is simply
        # slow is chased three times, not every day for three weeks.
        if age not in thresholds:
            continue
        vendor = db.query(Company).filter(Company.id == d.entity_id).first()
        if not vendor or vendor.deleted_at:
            continue
        # Anything later for this kind means it came back — stop chasing.
        moved_on = (
            db.query(Document.id)
            .filter(
                Document.entity_type == "company", Document.entity_id == vendor.id,
                Document.doc_type == d.doc_type, Document.deleted_at.is_(None),
                Document.status.in_(("pending_review", "signed")),
            )
            .first()
        )
        if moved_on:
            continue
        targets = _audience(db, d.uploaded_by)
        if not targets:
            continue
        label = _LABEL[d.doc_type]
        expired = age >= UNRETURNED_EXPIRY_DAYS
        notify(
            db, user_ids=targets, actor_id=None,
            kind="vendor_agreement_unreturned",
            title=(
                f"{vendor.name}'s {label} reply link has expired — send it again"
                if expired else
                f"{vendor.name} hasn't returned their {label} ({age} days)"
            ),
            body=(
                "A reply to the original email will now be discarded, so it has "
                "to go out again." if expired else None
            ),
            entity_type="company", entity_id=vendor.id,
            also_email=True, email_link_path="/admin/vendors",
            party_targets={"recruiter": targets},
            email_context={
                "vendor_name": vendor.name, "agreement": label, "days": age,
            },
            bd_copy=False,
            email_dedupe_key=f"agreement-unreturned:{d.id}:{age}",
            in_app_dedupe_window_hours=20,
        )
        sent += 1
    db.commit()
    log.info("unreturned agreement nudges: %s", sent)
    return {"nudged": sent, "scanned": len(rows)}


def send_rejected_agreement_nudges(db: Session) -> dict:
    """A rejected agreement nobody asked the vendor to resend.

    Invisible otherwise: the drawer shows "not signed", which looks identical
    to never having started, so it falls out of everyone's head.
    """
    today = date.today()
    now = datetime.now(timezone.utc)
    rows = (
        db.query(Document)
        .filter(
            Document.entity_type == "company",
            Document.doc_type.in_(("nda", "msa")),
            Document.status == "rejected",
            Document.deleted_at.is_(None),
            Document.created_at < now - timedelta(days=REVIEW_NUDGE_DAYS),
        )
        .all()
    )
    sent = 0
    for d in rows:
        vendor = db.query(Company).filter(Company.id == d.entity_id).first()
        if not vendor or vendor.deleted_at:
            continue
        # A later send means somebody did ask again; a later pending/signed
        # means it is already back.
        followed_up = (
            db.query(Document.id)
            .filter(
                Document.entity_type == "company", Document.entity_id == vendor.id,
                Document.doc_type == d.doc_type, Document.deleted_at.is_(None),
                Document.created_at > d.created_at,
            )
            .first()
        )
        if followed_up:
            continue
        targets = _audience(db, d.uploaded_by)
        if not targets:
            continue
        label = _LABEL[d.doc_type]
        notify(
            db, user_ids=targets, actor_id=None,
            kind="vendor_agreement_rejected_stale",
            title=f"{vendor.name}'s {label} was rejected and never re-sent",
            entity_type="company", entity_id=vendor.id,
            also_email=True, email_link_path="/admin/vendors",
            party_targets={"recruiter": targets},
            email_context={"vendor_name": vendor.name, "agreement": label},
            bd_copy=False,
            email_dedupe_key=f"agreement-rejected:{d.id}:{today.isoformat()}",
            in_app_dedupe_window_hours=20,
        )
        sent += 1
    db.commit()
    log.info("rejected-agreement nudges: %s", sent)
    return {"nudged": sent, "scanned": len(rows)}


def send_deployment_ending_nudges(db: Session) -> dict:
    """Deployments whose billing period is running out.

    billing_end IS the SOW expiry, and an extension is a NEW deployment with a
    fresh SOW rather than an edit — so this is the trigger for that
    conversation, not a diary note.
    """
    today = date.today()
    horizon = today + timedelta(days=max(DEPLOYMENT_END_DAYS))
    rows = (
        db.query(Deployment)
        .filter(
            Deployment.status.in_(("pending", "active")),
            Deployment.deleted_at.is_(None),
            Deployment.billing_end.isnot(None),
            Deployment.billing_end >= today,
            Deployment.billing_end <= horizon,
        )
        .all()
    )
    sent = 0
    for dep in rows:
        days = (dep.billing_end - today).days
        if days not in DEPLOYMENT_END_DAYS:
            continue
        targets = _audience(db, dep.created_by_id)
        if not targets:
            continue
        vendor = db.query(Company.name).filter(Company.id == dep.vendor_company_id).scalar()
        who = db.query(Candidate.full_name).filter(Candidate.id == dep.candidate_id).scalar()
        notify(
            db, user_ids=targets, actor_id=None,
            kind="deployment_ending",
            title=(
                f"{who or 'A contractor'} at {vendor or 'a vendor'} ends "
                f"{'tomorrow' if days == 1 else f'in {days} days'}"
            ),
            body=(
                "Extending means a new SOW, so start that now if it is going ahead."
                if days > 1 else
                "The SOW expires with it."
            ),
            entity_type="company", entity_id=dep.vendor_company_id,
            also_email=True, email_link_path=f"/admin/deployments?open={d.id}",
            party_targets={"recruiter": targets},
            email_context={
                "vendor_name": vendor or "a vendor",
                "contractor_name": who or "A contractor",
                "days": days,
            },
            bd_copy=False,
            # Keyed on the threshold, not the day: each of 30/15/7/1 fires once.
            email_dedupe_key=f"deployment-ending:{dep.id}:{days}",
            in_app_dedupe_window_hours=20,
        )
        sent += 1
    db.commit()
    log.info("deployment-ending nudges: %s of %s in window", sent, len(rows))
    return {"nudged": sent, "in_window": len(rows)}


def send_missing_sow_nudges(db: Session) -> dict:
    """Someone is working without the paperwork that governs it.

    The SOW gate refuses to GENERATE one without a signed MSA, but nothing
    stops a deployment going active with no SOW at all — the gate is on
    generation, not on work starting.
    """
    today = date.today()
    rows = (
        db.query(Deployment)
        .filter(
            Deployment.status == "active",
            Deployment.deleted_at.is_(None),
            Deployment.billing_start.isnot(None),
            Deployment.billing_start <= today,
        )
        .all()
    )
    sent = 0
    for dep in rows:
        signed_sow = (
            db.query(Document.id)
            .filter(
                Document.entity_type == "deployment", Document.entity_id == dep.id,
                Document.doc_type == "sow", Document.signed_at.isnot(None),
                Document.deleted_at.is_(None),
            )
            .first()
        )
        if signed_sow:
            continue
        targets = _audience(db, dep.created_by_id)
        if not targets:
            continue
        vendor = db.query(Company.name).filter(Company.id == dep.vendor_company_id).scalar()
        who = db.query(Candidate.full_name).filter(Candidate.id == dep.candidate_id).scalar()
        notify(
            db, user_ids=targets, actor_id=None,
            kind="deployment_sow_missing",
            title=f"{who or 'A contractor'} is working without a signed SOW",
            entity_type="company", entity_id=dep.vendor_company_id,
            also_email=True, email_link_path=f"/admin/deployments?open={d.id}",
            party_targets={"recruiter": targets},
            email_context={
                "vendor_name": vendor or "a vendor",
                "contractor_name": who or "A contractor",
            },
            bd_copy=False,
            # Weekly, not daily: this is a standing gap somebody has to chase
            # through a vendor, not something fixable the same morning.
            email_dedupe_key=f"sow-missing:{dep.id}:{today.isocalendar()[1]}",
            in_app_dedupe_window_hours=160,
        )
        sent += 1
    db.commit()
    log.info("missing-SOW nudges: %s of %s active", sent, len(rows))
    return {"nudged": sent, "active": len(rows)}


def send_checkin_due_nudges(db: Session) -> dict:
    """30-day cadence (2026-08-31): each RM owner gets ONE email
    listing every active deployment of theirs with no check-in in 30 days —
    grouped like Remind-all, never per-deployment spam. Owner = rm_owner_id,
    falling back to whoever opened the deployment. Dedupe: once per owner per
    calendar month."""
    from app.models.deployment import DeploymentCheckin

    today = date.today()
    cutoff = today - timedelta(days=30)
    deps = (
        db.query(Deployment)
        .filter(Deployment.deleted_at.is_(None), Deployment.status == "active")
        .all()
    )
    by_owner: dict[str, list] = {}
    for dep in deps:
        started = dep.billing_start or (dep.created_at.date() if dep.created_at else today)
        if started > cutoff:
            continue  # too young to be due
        last = (
            db.query(DeploymentCheckin.checkin_date)
            .filter(DeploymentCheckin.deployment_id == dep.id)
            .order_by(DeploymentCheckin.created_at.desc())
            .limit(1)
            .scalar()
        )
        if last and last > cutoff:
            continue
        owner = dep.rm_owner_id or dep.created_by_id
        if owner:
            by_owner.setdefault(owner, []).append(dep)

    sent = 0
    for owner, rows in by_owner.items():
        if not _audience(db, owner):
            continue
        details = []
        for dep in rows[:20]:
            who = db.query(Candidate.full_name).filter(Candidate.id == dep.candidate_id).scalar()
            client = db.query(Company.name).filter(Company.id == dep.vendor_company_id).scalar()
            details.append((who or "A contractor", f"at {client or 'the client'} — no check-in in 30+ days"))
        n = len(rows)
        notify(
            db, user_ids=[owner], actor_id=None,
            kind="deployment_checkin_due",
            title=f"{n} deployment{'s' if n != 1 else ''} waiting on your check-in",
            body="A colour and one line each is enough — the note is the record.",
            entity_type=None, entity_id=None,
            also_email=True,
            email_link_path=(
                f"/admin/deployments?open={rows[0].id}" if n == 1 else "/admin/deployments"
            ),
            email_details=details,
            email_context={"count": n, "plural": "s" if n != 1 else ""},
            bd_copy=False,
            email_dedupe_key=f"checkin-due:{owner}:{today.strftime('%Y-%m')}",
        )
        sent += 1
    return {"owners_nudged": sent, "deployments_due": sum(len(v) for v in by_owner.values())}
