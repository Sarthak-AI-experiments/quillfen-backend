"""Lead scoring.

score = seniority_weight(designation) + segment_weight(segment)
        + (20 if demand_signal present else 0)

Seniority: VP/CTO/Director = 30; Head/Sr Manager = 20; Manager = 10; else 0.
Segment:   MNC/GCC = 30; Enterprise = 20; MidMarket = 10; else 0.

The pure `compute_lead_score` is unit-testable in isolation. `score_for_lead`
resolves designation (from the lead's contact) and segment (from that contact's
account/company) before computing — recompute on relevant field change.
"""
from __future__ import annotations

import re
from typing import Optional

from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.models.company import CompanyContact, Company


def _seniority_weight(designation: Optional[str]) -> int:
    if not designation:
        return 0
    d = designation.lower()
    # Order matters: check the most senior tokens first.
    if re.search(r"\b(vp|vice president|cto|ceo|cfo|coo|director)\b", d):
        return 30
    if re.search(r"\b(head|sr\.?\s*manager|senior manager)\b", d):
        return 20
    if re.search(r"\bmanager\b", d):
        return 10
    return 0


def _segment_weight(segment: Optional[str]) -> int:
    if not segment:
        return 0
    s = segment.strip().lower()
    if s in ("mnc", "gcc"):
        return 30
    if s == "enterprise":
        return 20
    if s == "midmarket" or s == "mid market" or s == "mid-market":
        return 10
    return 0


def compute_lead_score(
    *,
    designation: Optional[str],
    segment: Optional[str],
    demand_signal: Optional[str],
) -> int:
    score = _seniority_weight(designation) + _segment_weight(segment)
    if (demand_signal or "").strip():
        score += 20
    return score


def score_for_lead(db: Session, lead: Lead) -> int:
    """Resolve designation + segment from the lead's contact/account and compute."""
    designation = None
    segment = None
    if lead.contact_id:
        contact = db.query(CompanyContact).filter(CompanyContact.id == lead.contact_id).first()
        if contact is not None:
            designation = contact.designation or contact.title
            company = db.query(Company).filter(Company.id == contact.company_id).first()
            if company is not None:
                # `segment` lives on companies (added in the Account extension);
                # fall back gracefully if the column/value is absent.
                segment = getattr(company, "segment", None)
    return compute_lead_score(
        designation=designation,
        segment=segment,
        demand_signal=lead.demand_signal,
    )
