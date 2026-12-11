"""Account & contact hygiene report (M2).

Weekly job that surfaces data-quality gaps:
  - sales contacts missing designation OR email,
  - accounts/contacts untouched for 60+ days (no activity logged).

`compute_hygiene` returns the structured findings (also exposed via an on-demand
endpoint). `send_hygiene_report` is the Celery entry point — it computes the
findings and emails a digest to account owners (and is a no-op when there's
nothing to report).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.services.email_outbox import queue_email
from app.services.report_emails import build_report_email, severity_tone
from typing import Dict, List

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.company import Company, CompanyContact
from app.models.activity import Activity
from app.models.user import User
from app.config import get_settings


log = logging.getLogger(__name__)

STALE_DAYS = 60


def _last_activity_by_account(db: Session, company_ids: List[str]) -> Dict[str, datetime]:
    """Most-recent activity timestamp per account (activities logged on the
    company entity)."""
    if not company_ids:
        return {}
    rows = (
        db.query(Activity.entity_id, func.max(Activity.created_at))
        .filter(Activity.entity_type == "company", Activity.entity_id.in_(company_ids))
        .group_by(Activity.entity_id)
        .all()
    )
    return {eid: ts for eid, ts in rows}


def compute_hygiene(db: Session) -> Dict:
    """Return hygiene findings across all active accounts/contacts."""
    now = datetime.now(timezone.utc)
    stale_cutoff = now - timedelta(days=STALE_DAYS)

    accounts = (
        db.query(Company)
        .filter(Company.deleted_at.is_(None), Company.company_type == "client")
        .all()
    )
    account_ids = [a.id for a in accounts]
    last_activity = _last_activity_by_account(db, account_ids)

    names = {a.id: a.name for a in accounts}

    # Sales contacts (level IS NULL) missing designation or email.
    incomplete_contacts = []
    for c in (
        db.query(CompanyContact)
        .filter(CompanyContact.level.is_(None))
        .all()
    ):
        missing = []
        if not (c.designation or c.title):
            missing.append("designation")
        if not c.email:
            missing.append("email")
        if missing:
            incomplete_contacts.append({
                "id": c.id, "contact_id": c.id, "company_id": c.company_id,
                "company_name": names.get(c.company_id),
                "full_name": c.full_name or c.name,
                "designation": c.designation or c.title,
                "missing": missing,
            })

    # Accounts untouched 60+ days (no activity, or last activity older than cutoff).
    stale_accounts = []
    for a in accounts:
        last = last_activity.get(a.id)
        if last is None or last < stale_cutoff:
            stale_accounts.append({
                "id": a.id, "company_id": a.id, "name": a.name,
                "company_type": a.company_type, "owner_id": a.owner_id,
                "last_activity_at": last.isoformat() if last else None,
                "last_activity": last.isoformat() if last else None,
            })

    return {
        "incomplete_contacts": incomplete_contacts,
        "stale_accounts": stale_accounts,
        "counts": {
            "incomplete_contacts": len(incomplete_contacts),
            "stale_accounts": len(stale_accounts),
        },
    }


def send_hygiene_report(db: Session) -> Dict:
    """Email a per-owner hygiene digest. No-op when there are no findings or no
    recipients configured."""
    findings = compute_hygiene(db)
    if not (findings["incomplete_contacts"] or findings["stale_accounts"]):
        return {"recipients": 0, **findings["counts"]}

    # Group stale accounts by owner; incomplete contacts attach to their account
    # owner where resolvable.
    by_owner: Dict[str, Dict[str, list]] = {}
    owner_of_company: Dict[str, str] = {}
    for sa in findings["stale_accounts"]:
        if sa["owner_id"]:
            owner_of_company[sa["company_id"]] = sa["owner_id"]
            by_owner.setdefault(sa["owner_id"], {"stale": [], "contacts": []})["stale"].append(sa)

    # Resolve owners for incomplete-contact companies.
    company_ids = {ic["company_id"] for ic in findings["incomplete_contacts"]}
    if company_ids:
        for cid, owner_id in db.query(Company.id, Company.owner_id).filter(
            Company.id.in_(company_ids)
        ).all():
            if owner_id:
                owner_of_company[cid] = owner_id
    for ic in findings["incomplete_contacts"]:
        owner_id = owner_of_company.get(ic["company_id"])
        if owner_id:
            by_owner.setdefault(owner_id, {"stale": [], "contacts": []})["contacts"].append(ic)

    if not by_owner:
        return {"recipients": 0, **findings["counts"]}

    users = {
        u.id: u for u in db.query(User).filter(
            User.id.in_(by_owner.keys()), User.active.is_(True)
        ).all()
    }
    fe = get_settings().frontend_url.rstrip("/")

    sent = 0
    for owner_id, buckets in by_owner.items():
        user = users.get(owner_id)
        if not user or not user.email:
            continue
        stale = buckets["stale"]
        contacts = buckets["contacts"]
        if not stale and not contacts:
            continue

        # Detail rows cap at 25 so a bad week doesn't produce a 3,000-row
        # email; the count in the stat block is the honest total.
        details: list[tuple[str, str]] = []
        for item in stale[:15]:
            details.append((item["name"], "untouched 60+ days"))
        for c in contacts[:10]:
            details.append((c["full_name"] or "(unnamed)", f"missing {', '.join(c['missing'])}"))
        total = len(stale) + len(contacts)
        extra = total - len(details)
        html, text = build_report_email(
            heading="Weekly data hygiene",
            lead=(
                f"{len(stale)} account(s) untouched for 60+ days"
                f" · {len(contacts)} contact(s) missing data."
            ),
            details=details or None,
            stat=(str(total), "records to review"),
            tone=severity_tone(total, warn_at=1, danger_at=25),
            badge="🧹",
            preheader=f"{total} record(s) need attention",
            note=f"{extra} more not listed — open the report for the full set." if extra > 0 else None,
            note_label="Truncated",
            cta_url=f"{fe}/admin/companies",
            cta_label="Open Companies",
        )

        queue_email(
            db, kind="hygiene_report", to_email=user.email,
            subject="Weekly data hygiene report", html=html, text=text,
            user_id=user.id, audience="system",
            dedupe_key=f"hygiene:{datetime.now(timezone.utc).date().isoformat()}:{user.id}",
        )
        db.commit()
        sent += 1

    return {"recipients": sent, **findings["counts"]}
