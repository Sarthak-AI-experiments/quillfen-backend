"""What happens when a client selects a vendor's candidate.

Until now: `decided_at` stamped, the requirement filled, the internal team
notified. Nothing reached the VENDOR, who at that moment needs to know they
have won, agree commercials, sign a SOW and get their person onboarded. All of
that lived in email and WhatsApp, invisible to the app — the same blindness the
vendor float had before it was fixed.

The branch is the whole design. Two vendor models with different economics:

  staffing    — their employee works as a contractor, billed monthly under a
                SOW per deployment. This creates a Deployment.
  recruitment — the candidate joins Acme payroll for a one-time commission.
                No deployment, no SOW; the engagement ends at hire.

A vendor marked `both` is treated as staffing when the selection came through a
vendor share, because that is the shape the work actually took.
"""
import logging
from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.company import Company
from app.models.deployment import Deployment
from app.models.jd import JDAssignment, JobDescription
from app.models.user import User
from app.services.activity import log as log_activity
from app.services.notifications import notify

log = logging.getLogger(__name__)


def _vendor_for(db: Session, assignment: JDAssignment) -> Optional[Company]:
    """The vendor behind a selected profile, if it came from one.

    Two routes in, because profiles arrive both ways: through a float (the
    share names the vendor) or attached directly to a candidate the vendor
    supplied earlier.
    """
    if assignment.vendor_share_id:
        from app.models.vendor_share import JDVendorShare

        share = (
            db.query(JDVendorShare)
            .filter(JDVendorShare.id == assignment.vendor_share_id)
            .first()
        )
        if share:
            v = (
                db.query(Company)
                .filter(Company.id == share.vendor_company_id, Company.deleted_at.is_(None))
                .first()
            )
            if v:
                return v
    cand = db.query(Candidate).filter(Candidate.id == assignment.candidate_id).first()
    if cand and cand.vendor_company_id:
        return (
            db.query(Company)
            .filter(Company.id == cand.vendor_company_id, Company.deleted_at.is_(None))
            .first()
        )
    return None


def on_profile_selected(
    db: Session, assignment: JDAssignment, actor_id: Optional[str]
) -> Optional[dict]:
    """Start the engagement side of a placement — vendor OR our own resource.

    After placement the recruiter's job is done and the RM team runs the
    deployment, so both origins get the same record and the same kickoff
    (Satish, 2026-08-30: vendor deployments carry the same weight as internal).

    Deliberately does NOT commit: it runs inside the selection endpoint's
    transaction, so a failure here must not half-apply the selection itself.
    """
    vendor = _vendor_for(db, assignment)
    if not vendor:
        return _on_own_selected(db, assignment, actor_id)

    jd = db.query(JobDescription).filter(JobDescription.id == assignment.jd_id).first()
    cand = db.query(Candidate).filter(Candidate.id == assignment.candidate_id).first()
    if not cand:
        log.warning("selected assignment %s has no candidate", assignment.id)
        return None

    # A recruitment vendor is paid once and the person joins our payroll —
    # there is no deployment to run, but there IS money owed.
    if (vendor.vendor_type or "staffing") == "recruitment":
        from app.models.placement_commission import PlacementCommission

        # The rate is SNAPSHOTTED, not referenced: changing the vendor's
        # standard commission next year must not rewrite what was owed on this
        # hire. The amount is computed only when it can be — a percentage needs
        # an annual CTC the app does not hold, so that is filled in later.
        amount = None
        if vendor.commission_value is not None and vendor.commission_unit == "amount":
            amount = vendor.commission_value
        com = PlacementCommission(
            vendor_company_id=vendor.id,
            candidate_id=cand.id,
            jd_id=assignment.jd_id,
            assignment_id=assignment.id,
            status="due",
            rate_value=vendor.commission_value,
            rate_unit=vendor.commission_unit,
            amount=amount,
            created_by_id=actor_id,
        )
        db.add(com)
        db.flush()
        log_activity(
            db, entity_type="company", entity_id=vendor.id,
            action="placement_won", actor_id=actor_id,
            payload={"candidate": cand.full_name, "jd_id": assignment.jd_id,
                     "commission_id": com.id},
        )
        _notify_vendor_team(
            db, vendor=vendor, jd=jd, cand=cand, actor_id=actor_id,
            kind="recruitment",
        )
        return {"kind": "recruitment", "vendor_id": vendor.id, "commission_id": com.id}

    # Staffing: this is a deployment.
    dep = Deployment(
        vendor_company_id=vendor.id,
        candidate_id=cand.id,
        jd_id=assignment.jd_id,
        assignment_id=assignment.id,
        status="pending",
        origin="new",
        # The rate the vendor quoted for THIS person carries over as the
        # starting point; it is renegotiated per deployment thereafter.
        monthly_rate=assignment.quoted_monthly_rate,
        rate_currency=assignment.quoted_currency or "INR",
        role=jd.title if jd else None,
        work_location=jd.location if jd else None,
        created_by_id=actor_id,
    )
    db.add(dep)
    db.flush()

    log_activity(
        db, entity_type="company", entity_id=vendor.id,
        action="deployment_started", actor_id=actor_id,
        payload={"deployment_id": dep.id, "candidate": cand.full_name,
                 "jd_id": assignment.jd_id},
    )
    _notify_vendor_team(
        db, vendor=vendor, jd=jd, cand=cand, actor_id=actor_id,
        kind="staffing", deployment_id=dep.id,
    )
    log.info("deployment %s opened for %s at %s", dep.id, cand.full_name, vendor.name)
    return {"kind": "staffing", "vendor_id": vendor.id, "deployment_id": dep.id}


def _on_own_selected(
    db: Session, assignment: JDAssignment, actor_id: Optional[str]
) -> Optional[dict]:
    """An own bench resource was placed: open the deployment against the
    Requirement's client company — the counterparty we bill. This is the
    bench-to-billing moment; without it a placed resource never reaches
    Deployed and the ending/SOW reminders have nothing to watch."""
    from app.services.notifications import notify
    from app.services.vendor_notify import _team, _active

    jd = db.query(JobDescription).filter(JobDescription.id == assignment.jd_id).first()
    cand = db.query(Candidate).filter(Candidate.id == assignment.candidate_id).first()
    if not cand:
        log.warning("selected assignment %s has no candidate", assignment.id)
        return None

    parties = _team(db, jd) if jd else {"recruiter": []}
    if actor_id:
        parties["recruiter"] = list(dict.fromkeys(parties.get("recruiter", []) + [actor_id]))
    parties = {k: _active(db, v) for k, v in parties.items()}
    targets = list(dict.fromkeys(sum(parties.values(), [])))

    client = None
    if jd and jd.client_company_id:
        client = (
            db.query(Company)
            .filter(Company.id == jd.client_company_id, Company.deleted_at.is_(None))
            .first()
        )
    if not client:
        # The deployment table needs a counterparty; without a client on the
        # Requirement it cannot open. Tell the team instead of failing silent.
        if targets and jd:
            notify(
                db, user_ids=targets, actor_id=actor_id,
                kind="deployment_started",
                title=f"{cand.full_name} placed — set the client to open the deployment",
                body=(
                    "The requirement has no client company, so the deployment "
                    "record could not open automatically. Set the client on the "
                    "requirement and re-place the profile."
                ),
                entity_type="job_description", entity_id=jd.id,
                also_email=True, email_link_path=f"/admin/jds?id={jd.id}",
                party_targets=parties,
                email_context={
                    "contractor_name": cand.full_name,
                    "vendor_name": "the client",
                },
                bd_copy=False,
                email_dedupe_key=f"deployment-started-noclient:{assignment.id}",
            )
        log.warning("own placement %s has no client company; deployment not opened", assignment.id)
        return None

    dep = Deployment(
        vendor_company_id=client.id,
        candidate_id=cand.id,
        jd_id=assignment.jd_id,
        assignment_id=assignment.id,
        status="pending",
        origin="new",
        monthly_rate=assignment.quoted_monthly_rate,
        rate_currency=assignment.quoted_currency or "INR",
        role=jd.title if jd else None,
        work_location=jd.location if jd else None,
        created_by_id=actor_id,
    )
    db.add(dep)
    db.flush()

    log_activity(
        db, entity_type="company", entity_id=client.id,
        action="deployment_started", actor_id=actor_id,
        payload={"deployment_id": dep.id, "candidate": cand.full_name,
                 "jd_id": assignment.jd_id, "origin": "own_resource"},
    )
    if targets:
        notify(
            db, user_ids=targets, actor_id=actor_id,
            kind="deployment_started",
            title=f"{cand.full_name} deployed to {client.name} — add SOW and billing dates",
            body=(
                "The deployment record is open. Nothing is billable until the "
                "SOW is signed and the billing dates are set."
            ),
            entity_type="company", entity_id=client.id,
            also_email=True, email_link_path=f"/admin/deployments?open={dep.id}",
            party_targets=parties,
            email_context={
                "contractor_name": cand.full_name,
                "vendor_name": client.name,
            },
            bd_copy=False,
            email_dedupe_key=f"deployment-started:{dep.id}",
        )
    log.info("own deployment %s opened for %s at %s", dep.id, cand.full_name, client.name)
    return {"kind": "own", "client_id": client.id, "deployment_id": dep.id}


def _notify_vendor_team(
    db: Session, *, vendor: Company, jd: Optional[JobDescription],
    cand: Candidate, actor_id: Optional[str], kind: str,
    deployment_id: Optional[str] = None,
) -> None:
    """Tell the requirement team what now needs doing on the vendor side.

    Deliberately a next-action, not a congratulation: the win is already
    visible in the requirement. What is NOT visible is that paperwork and
    commercials are now owed.
    """
    from app.services.vendor_notify import _team, _active

    if not jd:
        return
    parties = _team(db, jd)
    if actor_id:
        parties["recruiter"] = list(dict.fromkeys(parties["recruiter"] + [actor_id]))
    parties = {k: _active(db, v) for k, v in parties.items()}
    targets = list(dict.fromkeys(sum(parties.values(), [])))
    if not targets:
        return

    if kind == "recruitment":
        title = f"{cand.full_name} placed — {vendor.name} commission is due"
        # Commissions aren't handled in the app (Satish, 2026-08-31) — the
        # record is kept for the books, but the settling happens outside.
        body = (
            f"They joined from {vendor.name}. Settle the commission with the "
            "vendor directly — it isn't tracked in the app."
        )
    else:
        title = f"{cand.full_name} selected — start the engagement with {vendor.name}"
        body = (
            "Agree the rate and dates, then generate the SOW. Nothing is "
            "billable until it is signed."
        )
    notify(
        db, user_ids=targets, actor_id=actor_id,
        kind="vendor_engagement_started",
        title=title,
        body=body,
        entity_type="job_description", entity_id=jd.id,
        also_email=True,
        email_link_path=f"/admin/deployments?open={deployment_id}" if deployment_id else f"/admin/jds?id={jd.id}",
        party_targets=parties,
        email_context={
            "jd_code": jd.code, "jd_title": jd.title,
            "vendor_name": vendor.name, "candidate_name": cand.full_name,
        },
        # One per selection, not per recipient-refresh.
        email_dedupe_key=f"vendor-engagement:{deployment_id or cand.id}",
        # The actor must be told too. notify() drops them by default — right
        # for "X did this", wrong here: this is a NEXT ACTION ("agree terms,
        # get the SOW signed") and the person who selected is exactly who has
        # to do it. Without this the common case — a recruiter selecting their
        # own candidate — notifies nobody at all.
        include_actor=True,
        bd_copy=False,
    )


def create_followon(
    db: Session, *, previous: Deployment, origin: str, actor_id: str,
    billing_start: date, billing_end: date,
    monthly_rate: Optional[float] = None,
    contractor_id: Optional[str] = None,
    work_location: Optional[str] = None,
) -> Deployment:
    """An extension, redeployment or replacement — always a NEW row.

    Never an edit of `previous`: its SOW is signed, and amending a signed
    document is not a thing we do. The predecessor is closed out and linked, so
    the chain reads as the real history — four extensions are four deployments,
    each with the terms that actually applied at the time.
    """
    dep = Deployment(
        vendor_company_id=previous.vendor_company_id, payroll=previous.payroll or "vendor",
        # A replacement swaps the person; everything else keeps them.
        candidate_id=contractor_id or previous.candidate_id,
        jd_id=previous.jd_id,
        assignment_id=previous.assignment_id,
        status="pending",
        origin=origin,
        previous_deployment_id=previous.id,
        monthly_rate=monthly_rate if monthly_rate is not None else previous.monthly_rate,
        rate_currency=previous.rate_currency,
        role=previous.role,
        work_location=work_location or previous.work_location,
        billing_start=billing_start,
        billing_end=billing_end,
        created_by_id=actor_id,
    )
    db.add(dep)
    # The predecessor ends when it was always going to end, not today — the
    # dates on its signed SOW are what they are.
    previous.status = "ended"
    db.flush()
    log_activity(
        db, entity_type="company", entity_id=previous.vendor_company_id,
        action=f"deployment_{origin}", actor_id=actor_id,
        payload={"deployment_id": dep.id, "previous_deployment_id": previous.id},
    )
    return dep


def chain_of(db: Session, deployment: Deployment) -> list[Deployment]:
    """Every deployment in this one's history, oldest first.

    What makes total tenure and rate-at-each-renewal answerable.
    """
    out: list[Deployment] = [deployment]
    seen = {deployment.id}
    cur = deployment
    while cur.previous_deployment_id and cur.previous_deployment_id not in seen:
        prev = (
            db.query(Deployment)
            .filter(Deployment.id == cur.previous_deployment_id)
            .first()
        )
        if not prev:
            break
        out.append(prev)
        seen.add(prev.id)
        cur = prev
    return list(reversed(out))
