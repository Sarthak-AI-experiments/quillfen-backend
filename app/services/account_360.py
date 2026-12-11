"""Account 360 aggregation (M2).

Builds the data behind the Account 360 view: contacts, leads, opportunities,
activities, and documents for a single account (company). Read-only; computed
on demand.

Leads belong to an account transitively (lead.contact_id -> company_contacts ->
company). Opportunities reference account_id directly (and also carry lead_id).
"""
from __future__ import annotations

from typing import Dict, List

from sqlalchemy.orm import Session

from app.models.company import Company, CompanyContact
from app.models.deployment import Deployment
from app.models.lead import Lead
from app.models.conversion import Opportunity
from app.models.activity import Activity
from app.models.document import Document


def _contact_ids_for(db: Session, company_id: str) -> List[str]:
    return [
        r[0]
        for r in db.query(CompanyContact.id)
        .filter(CompanyContact.company_id == company_id)
        .all()
    ]


def build_account_360(db: Session, company_id: str) -> Dict:
    """Return the full 360 payload for an account. Caller must have already
    verified the account is visible to the user."""
    company = db.query(Company).filter(
        Company.id == company_id, Company.deleted_at.is_(None)
    ).first()
    if company is None:
        return {}

    contact_ids = _contact_ids_for(db, company_id)

    # Leads attached to any of this account's contacts.
    leads = []
    lead_ids: List[str] = []
    if contact_ids:
        rows = (
            db.query(Lead)
            .filter(Lead.deleted_at.is_(None), Lead.contact_id.in_(contact_ids))
            .order_by(Lead.created_at.desc())
            .all()
        )
        leads = rows
        lead_ids = [l.id for l in rows]

    # Opportunities for the account (by account_id OR via its leads).
    opp_q = db.query(Opportunity).filter(Opportunity.deleted_at.is_(None))
    if lead_ids:
        opp_q = opp_q.filter(
            (Opportunity.account_id == company_id) | (Opportunity.lead_id.in_(lead_ids))
        )
    else:
        opp_q = opp_q.filter(Opportunity.account_id == company_id)
    opportunities = opp_q.order_by(Opportunity.created_at.desc()).all()

    # Activities: those on the company itself + on its leads + its opportunities.
    entity_keys = [("company", company_id)]
    entity_keys += [("lead", lid) for lid in lead_ids]
    entity_keys += [("opportunity", o.id) for o in opportunities]
    activities = []
    if entity_keys:
        # Build an OR over (entity_type, entity_id) pairs.
        from sqlalchemy import and_, or_, tuple_
        activities = (
            db.query(Activity)
            .filter(tuple_(Activity.entity_type, Activity.entity_id).in_(entity_keys))
            .order_by(Activity.created_at.desc())
            .limit(200)
            .all()
        )

    # Documents on the account's opportunities + the company.
    doc_keys = [("company", company_id)] + [("opportunity", o.id) for o in opportunities]
    documents = []
    if doc_keys:
        from sqlalchemy import tuple_
        documents = (
            db.query(Document)
            .filter(
                Document.deleted_at.is_(None),
                tuple_(Document.entity_type, Document.entity_id).in_(doc_keys),
            )
            .order_by(Document.created_at.desc())
            .all()
        )

    contacts = (
        db.query(CompanyContact)
        .filter(CompanyContact.company_id == company_id)
        .order_by(CompanyContact.level.nullslast(), CompanyContact.created_at.desc())
        .all()
    )

    return {
        "account": company,
        "contacts": contacts,
        "leads": leads,
        "opportunities": opportunities,
        "activities": activities,
        "documents": documents,
        "counts": {
            "active_deployments": db.query(Deployment).filter(
                Deployment.vendor_company_id == company_id,
                Deployment.deleted_at.is_(None),
                Deployment.status == "active",
            ).count(),
            "contacts": len(contacts),
            "leads": len(leads),
            "opportunities": len(opportunities),
            "activities": len(activities),
            "documents": len(documents),
        },
    }
