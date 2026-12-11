"""Requirements (JD) scheduled automations — the weekday-morning check
(AUT-15 / 21 / 23 / 24 / 25) and the Monday standup digest (AUT-16).

Morning check, one aggregated email per person (never per-requirement):
  - stale: open requirements untouched 7d+ (AM cc'd at 14d+)      AUT-15
  - chase: submissions sitting in "submitted" 5d+                  AUT-23
  - due:   due within 3 days with open seats                       AUT-24
  - auto-hold: open, untouched 30d+, zero submissions → on_hold    AUT-25
  - unassigned 24h+ → separate nudge to the creator                AUT-21
  - vendor: floated 5d+ with no reply / links expiring       AUT-28, 29
  - deployments ending within 30 days, and any that have lapsed   AUT-30
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.jd import JobDescription, JDAssignment, JDRecruiter
from app.models.deployment import Deployment
from app.models.vendor_share import JDVendorShare
from app.models.company import Company
from app.models.user import User
from app.services.notifications import notify

log = logging.getLogger(__name__)

_FE_LIST = "/admin/jds"


def _open_jds(db: Session):
    return (
        db.query(JobDescription)
        .filter(JobDescription.deleted_at.is_(None), JobDescription.status == "open")
        .all()
    )


def _workers(db: Session, jd: JobDescription) -> list[str]:
    ids = [jd.assigned_to_user_id] if jd.assigned_to_user_id else []
    ids += [r.user_id for r in db.query(JDRecruiter).filter(JDRecruiter.jd_id == jd.id).all()]
    return ids


def _active(db: Session, uid: str) -> bool:
    return bool(db.query(User.id).filter(User.id == uid, User.active.is_(True)).first())


def send_jd_stale_nudges(db: Session) -> dict:
    """Weekday-morning requirements check. One email per person with every
    section that applies to them; auto-hold runs first so held rows drop out."""
    now = datetime.now(timezone.utc)
    today = now.date()
    open_jds = _open_jds(db)

    # ── AUT-25: auto-hold zombies (open, 30d+ untouched, zero submissions) ──
    held = []
    for jd in list(open_jds):
        age = (now - jd.updated_at).days if jd.updated_at else 999
        subs = (
            db.query(JDAssignment)
            .filter(JDAssignment.jd_id == jd.id, JDAssignment.deleted_at.is_(None))
            .count()
        )
        if age >= 30 and subs == 0:
            jd.status = "on_hold"
            held.append(jd)
            open_jds.remove(jd)
            targets = list(dict.fromkeys(_workers(db, jd) + ([jd.handler_user_id] if jd.handler_user_id else []) + ([jd.created_by_id] if jd.created_by_id else [])))
            targets = [t for t in targets if _active(db, t)]
            if targets:
                notify(
                    db, user_ids=targets, actor_id=None,
                    kind="jd_status_changed",
                    title=f"{jd.code} auto-held — 30 days without activity",
                    body="Reopen it from the requirement page if it's still live.",
                    entity_type="job_description", entity_id=jd.id,
                    also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
                    party_targets={"recruiter": targets, "account_manager": targets, "co_recruiters": targets},
                    email_context={"jd_code": jd.code, "jd_title": jd.title, "status": "on hold", "actor_name": "Automation", "client": "—"},
                    email_dedupe_key=f"jd-autohold:{jd.id}",
                    bd_copy=False,
                )
    if held:
        db.commit()

    # ── Build per-user sections ──────────────────────────────────────────────
    sections: dict[str, dict[str, list[str]]] = {}

    def add(uid: str, key: str, line: str) -> None:
        sections.setdefault(uid, {}).setdefault(key, []).append(line)

    # AUT-15: stale 7d+
    for jd in open_jds:
        age = (now - jd.updated_at).days if jd.updated_at else 999
        if age < 7:
            continue
        targets = _workers(db, jd)
        if age >= 14 and jd.handler_user_id:
            targets.append(jd.handler_user_id)
        for uid in dict.fromkeys(targets):
            add(uid, "stale", f"• {jd.code} — {jd.title} ({age}d without activity)")

    # AUT-23: submissions sitting in "submitted" 5d+
    cutoff = now - timedelta(days=5)
    waiting = (
        db.query(JDAssignment)
        .filter(
            JDAssignment.deleted_at.is_(None),
            JDAssignment.status == "submitted",
            JDAssignment.created_at <= cutoff,
        )
        .all()
    )
    jd_by_id = {j.id: j for j in open_jds}
    for a in waiting:
        jd = jd_by_id.get(a.jd_id)
        if not jd:
            continue
        days = (now - a.created_at).days
        for uid in dict.fromkeys(_workers(db, jd) + ([jd.handler_user_id] if jd.handler_user_id else [])):
            add(uid, "chase", f"• {jd.code} — a submission has waited {days}d for a client response")

    # AUT-24: due within 3 days with open seats
    for jd in open_jds:
        if not jd.due_date:
            continue
        days_left = (jd.due_date - today).days
        if 0 <= days_left <= 3:
            for uid in dict.fromkeys(_workers(db, jd) + ([jd.handler_user_id] if jd.handler_user_id else [])):
                add(uid, "due", f"• {jd.code} — {jd.title} due {jd.due_date.isoformat()} ({days_left}d left)")

    # ── AUT-28/29: vendor floats gone quiet, and links about to lapse ──────
    # Folded into this email deliberately: a separate beat job would mean a
    # second morning interruption for the same person about the same work.
    vendor_cut = now - timedelta(days=5)
    quiet = (
        db.query(JDVendorShare)
        .filter(
            JDVendorShare.deleted_at.is_(None),
            JDVendorShare.status.in_(["sent", "viewed"]),
            JDVendorShare.sent_at <= vendor_cut,
        )
        .all()
    )
    vendor_names = dict(
        db.query(Company.id, Company.name)
        .filter(Company.id.in_([s.vendor_company_id for s in quiet])).all()
    ) if quiet else {}
    for s in quiet:
        jd = jd_by_id.get(s.jd_id)
        if not jd:
            continue  # requirement closed or held — chasing it would be noise
        days = (now - s.sent_at).days
        who = vendor_names.get(s.vendor_company_id) or s.contact_email or "a vendor"
        for uid in dict.fromkeys(
            _workers(db, jd) + ([jd.handler_user_id] if jd.handler_user_id else [])
            + ([s.sent_by_id] if s.sent_by_id else [])
        ):
            add(uid, "vendor_quiet", f"• {jd.code} — {who} has not replied in {days}d")

    # Expiring links: warn while a resend still helps, not after.
    soon = now + timedelta(days=3)
    expiring = (
        db.query(JDVendorShare)
        .filter(
            JDVendorShare.deleted_at.is_(None),
            JDVendorShare.status.in_(["sent", "viewed"]),
            JDVendorShare.reply_expires_at.isnot(None),
            JDVendorShare.reply_expires_at > now,
            JDVendorShare.reply_expires_at <= soon,
        )
        .all()
    )
    exp_names = dict(
        db.query(Company.id, Company.name)
        .filter(Company.id.in_([s.vendor_company_id for s in expiring])).all()
    ) if expiring else {}
    for s in expiring:
        jd = jd_by_id.get(s.jd_id)
        if not jd:
            continue
        # Round UP: a link with 1.6 days left expires "in 2 days" to a human,
        # and .days truncation would call it 1 and read as more urgent than it
        # is. Sub-24h lands on 1, never 0 — "expires in 0d" is nonsense.
        secs = (s.reply_expires_at - now).total_seconds()
        left = max(1, -(-secs // 86400))
        who = exp_names.get(s.vendor_company_id) or s.contact_email or "a vendor"
        for uid in dict.fromkeys(
            _workers(db, jd) + ([s.sent_by_id] if s.sent_by_id else [])
        ):
            add(uid, "vendor_expiring",
                f"• {jd.code} — {who}'s link expires in {int(left)}d (Resend on their row)")

    # ── AUT-30: deployments running out ──────────────────────────────────────
    # SOW expiry IS the deployment end date (Satish), so this one query covers
    # both. Folded into the same morning email rather than a new beat job — a
    # second interruption about the same work helps nobody.
    horizon = today + timedelta(days=30)
    ending = (
        db.query(Deployment)
        .filter(
            Deployment.deleted_at.is_(None),
            Deployment.status == "active",
            Deployment.billing_end.isnot(None),
            Deployment.billing_end <= horizon,
        )
        .all()
    )
    if ending:
        dep_vendors = dict(
            db.query(Company.id, Company.name)
            .filter(Company.id.in_([d.vendor_company_id for d in ending])).all()
        )
        from app.models.candidate import Candidate

        dep_people = dict(
            db.query(Candidate.id, Candidate.full_name)
            .filter(Candidate.id.in_([d.candidate_id for d in ending])).all()
        )
        for dep in ending:
            who = dep_people.get(dep.candidate_id) or "A contractor"
            vend = dep_vendors.get(dep.vendor_company_id) or "a vendor"
            left = (dep.billing_end - today).days
            # Whoever opened it, plus the requirement team — the same people
            # who would have to decide on an extension.
            targets = [dep.created_by_id] if dep.created_by_id else []
            jd = jd_by_id.get(dep.jd_id)
            if jd:
                targets += _workers(db, jd)
                if jd.handler_user_id:
                    targets.append(jd.handler_user_id)
            line = (
                f"• {who} ({vend}) — deployment ended {abs(left)}d ago, still marked active"
                if left < 0 else
                f"• {who} ({vend}) — deployment ends in {left}d ({dep.billing_end.isoformat()})"
            )
            for uid in dict.fromkeys(t for t in targets if t):
                add(uid, "deployments", line)

    titles = {
        "stale": "Need a pulse (7d+ without activity)",
        "chase": "Chase the client",
        "due": "Due soon",
        "vendor_quiet": "Chase the vendor (no reply in 5d+)",
        "vendor_expiring": "Vendor links about to expire",
        "deployments": "Deployments ending soon (extend or let them close)",
    }
    sent = 0
    for uid, secs in sections.items():
        if not _active(db, uid):
            continue
        parts = []
        total_items = 0
        for key in ("stale", "chase", "due", "vendor_quiet", "vendor_expiring", "deployments"):
            if secs.get(key):
                total_items += len(secs[key])
                parts.append(f"{titles[key]}:\n" + "\n".join(secs[key][:15]))
        if not parts:
            continue
        sent += notify(
            db, user_ids=[uid], actor_id=None,
            kind="jd_stale_nudge",
            title=f"{total_items} requirement item{'s' if total_items != 1 else ''} need attention",
            body="Your morning requirements check.",
            email_body="\n\n".join(parts) + "\n\nA submission, a note, or one click on ✓ active keeps things honest.",
            also_email=True,
            email_link_path=_FE_LIST,
            party_targets={"recruiter": [uid]},
            email_context={"count": total_items},
            email_dedupe_key=f"jd-stale:{today.isoformat()}",
            in_app_dedupe_window_hours=20,
            bd_copy=False,
        )

    # ── AUT-21: unassigned 24h+ → creator ────────────────────────────────────
    by_creator: dict[str, list[JobDescription]] = {}
    for jd in open_jds:
        if jd.assigned_to_user_id:
            continue
        age_h = (now - jd.created_at).total_seconds() / 3600 if jd.created_at else 999
        if age_h >= 24 and jd.created_by_id:
            by_creator.setdefault(jd.created_by_id, []).append(jd)
    unassigned_sent = 0
    for uid, jds in by_creator.items():
        if not _active(db, uid):
            continue
        unassigned_sent += notify(
            db, user_ids=[uid], actor_id=None,
            kind="jd_unassigned_nudge",
            title=f"{len(jds)} requirement{'s' if len(jds) != 1 else ''} still need a recruiter",
            body="Nobody is sourcing these yet.",
            email_body="\n".join(f"• {j.code} — {j.title}" for j in jds[:15]),
            also_email=True,
            email_link_path=_FE_LIST,
            party_targets={"creator": [uid]},
            email_context={"count": len(jds)},
            email_dedupe_key=f"jd-unassigned:{today.isoformat()}",
            in_app_dedupe_window_hours=20,
            bd_copy=False,
        )

    db.commit()
    return {
        "nudged": sent, "unassigned_nudged": unassigned_sent,
        "auto_held": len(held), "users_with_items": len(sections),
    }


def send_jd_weekly_digest(db: Session) -> dict:
    now = datetime.now(timezone.utc)
    week_ago = now - timedelta(days=7)
    jds = _open_jds(db)
    unassigned = [j for j in jds if not j.assigned_to_user_id]
    stale = [j for j in jds if j.updated_at and (now - j.updated_at).days >= 7]
    subs_week = (
        db.query(JDAssignment)
        .filter(JDAssignment.created_at >= week_ago, JDAssignment.deleted_at.is_(None))
        .count()
    )
    # The pipeline block (2026-08-27): profiles attached is activity, client
    # selections are the outcome — the digest said nothing about the latter.
    in_process = (
        db.query(JDAssignment)
        .filter(
            JDAssignment.status.in_(["submitted", "interviewing", "offered"]),
            JDAssignment.deleted_at.is_(None),
        )
        .count()
    )
    selected_week = (
        db.query(JDAssignment)
        .filter(
            JDAssignment.status == "placed",
            JDAssignment.decided_at >= week_ago,
            JDAssignment.deleted_at.is_(None),
        )
        .count()
    )
    # Profiles sitting in process for 7d+ with nothing happening — the chase
    # list that replaces the old per-stage emails.
    chase = (
        db.query(JDAssignment)
        .filter(
            JDAssignment.status.in_(["submitted", "interviewing", "offered"]),
            JDAssignment.deleted_at.is_(None),
            JDAssignment.updated_at < week_ago,
        )
        .count()
    )

    # Vendor supply line (2026-08-28): the digest covered the client side of
    # the pipeline but said nothing about the channel feeding it.
    shares_week = (
        db.query(JDVendorShare)
        .filter(JDVendorShare.sent_at >= week_ago, JDVendorShare.deleted_at.is_(None))
        .count()
    )
    vendor_profiles_week = (
        db.query(JDAssignment)
        .filter(
            JDAssignment.created_at >= week_ago,
            JDAssignment.vendor_share_id.isnot(None),
            JDAssignment.deleted_at.is_(None),
        )
        .count()
    )
    awaiting = (
        db.query(JDVendorShare)
        .filter(
            JDVendorShare.deleted_at.is_(None),
            JDVendorShare.status.in_(["sent", "viewed"]),
            JDVendorShare.sent_at < week_ago,
        )
        .count()
    )

    audience: set[str] = set()
    for j in jds:
        audience.update(_workers(db, j))
        if j.handler_user_id:
            audience.add(j.handler_user_id)

    body = (
        f"Open requirements: {len(jds)}\n"
        f"Stale 7d+: {len(stale)}\n"
        f"Unassigned: {len(unassigned)}\n\n"
        "Pipeline\n"
        f"Client selected last week: {selected_week}\n"
        f"In process now: {in_process}\n"
        f"Profiles attached last week: {subs_week}\n"
        + (f"Waiting 7d+ with no movement: {chase}\n" if chase else "")
        + (
            "\nVendors\n"
            f"Requirements floated last week: {shares_week}\n"
            f"Profiles from vendors last week: {vendor_profiles_week}\n"
            + (f"Floated 7d+ with no reply: {awaiting}\n" if awaiting else "")
            if (shares_week or vendor_profiles_week or awaiting) else ""
        )
        + "\nToday's standup list (stale first):\n"
        + "\n".join(
            f"• {j.code} — {j.title} ({(now - j.updated_at).days if j.updated_at else '?'}d)"
            for j in sorted(jds, key=lambda x: x.updated_at or now)[:20]
        )
    )
    sent = 0
    active_ids = {
        u.id for u in db.query(User).filter(User.id.in_(list(audience)), User.active.is_(True)).all()
    } if audience else set()
    if active_ids:
        sent = notify(
            db, user_ids=list(active_ids), actor_id=None,
            kind="jd_weekly_digest",
            title=(
                f"Requirements standup: {len(jds)} open · {len(stale)} stale"
                + (f" · {selected_week} selected" if selected_week else "")
            ),
            body=f"{len(jds)} open, {len(stale)} stale, {selected_week} client-selected last week.",
            email_body=body,
            also_email=True,
            email_link_path=_FE_LIST,
            party_targets={"recruiter": list(active_ids), "account_manager": list(active_ids)},
            email_context={"count": len(jds)},
            email_dedupe_key=f"jd-weekly:{now.date().isoformat()}",
            bd_copy=False,
        )
    db.commit()
    return {"sent": sent, "open": len(jds), "stale": len(stale)}
