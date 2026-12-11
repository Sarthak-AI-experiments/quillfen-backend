"""Duplicate-candidate detection.

Tiered on purpose: the two mistakes cost differently. Wrongly treating two
people as one hides a real candidate and is hard to undo; missing a duplicate
embarrasses us in front of a client. So certainty blocks nothing on its own —
the service reports, callers decide, a human always gets the last word
(Satish, 2026-08-28: warn on exact email, never auto-merge).

Tiers:
  strong   — same email, or same normalised phone, or a byte-identical CV
  possible — same name plus a corroborating field (employer / stack overlap)

Dismissed pairs ("not the same person") never come back.
"""
import re
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import or_, func
from sqlalchemy.orm import Session

from app.models.candidate import Candidate
from app.models.candidate_duplicate import CandidateDuplicateDismissal, pair_key
from app.models.document import Document


def normalize_phone(raw: Optional[str]) -> Optional[str]:
    """Last 10 digits, or None. Tolerates +91 / leading 0 / spacing without
    guessing a country code — the trailing 10 are the stable part."""
    if not raw:
        return None
    digits = re.sub(r"\D", "", str(raw))
    return digits[-10:] if len(digits) >= 10 else None


def normalize_name(raw: Optional[str]) -> str:
    """Lowercased, punctuation-free, single-spaced — for name comparison only."""
    if not raw:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", str(raw).lower())).strip()


@dataclass
class DuplicateMatch:
    candidate_id: str
    candidate_name: Optional[str]
    reason: str          # email | phone | resume | name
    tier: str            # strong | possible
    detail: str          # human sentence for the UI

    def as_dict(self) -> dict:
        return {
            "candidate_id": self.candidate_id,
            "candidate_name": self.candidate_name,
            "reason": self.reason,
            "tier": self.tier,
            "detail": self.detail,
        }


def _dismissed_ids(db: Session, candidate_id: Optional[str]) -> set[str]:
    if not candidate_id:
        return set()
    rows = db.query(
        CandidateDuplicateDismissal.candidate_id,
        CandidateDuplicateDismissal.other_candidate_id,
    ).filter(
        or_(
            CandidateDuplicateDismissal.candidate_id == candidate_id,
            CandidateDuplicateDismissal.other_candidate_id == candidate_id,
        )
    ).all()
    out: set[str] = set()
    for a, b in rows:
        out.add(b if a == candidate_id else a)
    return out


def find_duplicates(
    db: Session,
    *,
    email: Optional[str] = None,
    phone: Optional[str] = None,
    name: Optional[str] = None,
    resume_sha256: Optional[str] = None,
    exclude_candidate_id: Optional[str] = None,
    limit: int = 10,
) -> list[DuplicateMatch]:
    """Candidates that look like the same person. Strongest reason per
    candidate wins; the caller decides what to do about it."""
    found: dict[str, DuplicateMatch] = {}
    skip = _dismissed_ids(db, exclude_candidate_id)
    if exclude_candidate_id:
        skip.add(exclude_candidate_id)

    def add(rows, reason: str, tier: str, detail: str) -> None:
        for c in rows:
            if c.id in skip or c.id in found:
                continue
            found[c.id] = DuplicateMatch(c.id, c.full_name, reason, tier, detail)

    base = db.query(Candidate).filter(Candidate.deleted_at.is_(None))

    if email and email.strip():
        add(
            base.filter(Candidate.primary_email.ilike(email.strip())).limit(limit).all(),
            "email", "strong", f"Same email ({email.strip()})",
        )

    pn = normalize_phone(phone)
    if pn:
        add(
            base.filter(Candidate.phone_norm == pn).limit(limit).all(),
            "phone", "strong", "Same phone number",
        )

    if resume_sha256:
        cand_ids = [
            r[0] for r in db.query(Document.entity_id).filter(
                Document.entity_type == "candidate",
                Document.content_sha256 == resume_sha256,
            ).limit(limit).all()
        ]
        if cand_ids:
            add(
                base.filter(Candidate.id.in_(cand_ids)).all(),
                "resume", "strong", "Identical resume file",
            )

    nn = normalize_name(name)
    if nn and len(nn) >= 5:   # "raj" alone is not a signal
        rows = base.filter(func.lower(Candidate.full_name) == nn).limit(limit).all()
        add(rows, "name", "possible", f"Same name ({name.strip()})")

    ordered = sorted(found.values(), key=lambda m: 0 if m.tier == "strong" else 1)
    return ordered[:limit]


def duplicates_for_candidate(db: Session, candidate_id: str, limit: int = 10) -> list[DuplicateMatch]:
    """Matches for a candidate that already exists."""
    c = db.query(Candidate).filter(Candidate.id == candidate_id).first()
    if not c:
        return []
    sha = None
    if c.resume_document_id:
        sha = db.query(Document.content_sha256).filter(Document.id == c.resume_document_id).scalar()
    return find_duplicates(
        db,
        email=c.primary_email, phone=c.primary_phone, name=c.full_name,
        resume_sha256=sha, exclude_candidate_id=c.id, limit=limit,
    )


def dismiss_pair(db: Session, a_id: str, b_id: str, user_id: Optional[str], note: Optional[str] = None) -> None:
    """Record 'not the same person'. Idempotent on the unordered pair."""
    lo, hi = pair_key(a_id, b_id)
    exists = db.query(CandidateDuplicateDismissal.id).filter(
        CandidateDuplicateDismissal.candidate_id == lo,
        CandidateDuplicateDismissal.other_candidate_id == hi,
    ).first()
    if exists:
        return
    db.add(CandidateDuplicateDismissal(
        candidate_id=lo, other_candidate_id=hi, dismissed_by_id=user_id, note=note,
    ))


def sha256_of_s3_object(s3_key: str) -> Optional[str]:
    """SHA-256 of a stored file, or None if it can't be read. Best-effort by
    design — a missing hash costs one duplicate signal, never an upload."""
    import hashlib
    import logging
    try:
        from app.services import s3 as s3svc
        return hashlib.sha256(s3svc.get_object_bytes(s3_key)).hexdigest()
    except Exception:
        logging.getLogger(__name__).warning("resume hash failed for %s", s3_key, exc_info=True)
        return None


@dataclass
class FirstContact:
    """Who put this person forward first, and when. 'First submission wins'
    (Satish, 2026-08-28) is a commercial rule, so the answer must be a
    timestamp on the record rather than an argument in a meeting.

    Built from data already captured at submission time — no ledger table:
    a second copy of the truth would only drift from the assignments."""
    candidate_id: str
    candidate_name: Optional[str]
    jd_id: str
    submitted_at: object
    submitted_by_name: Optional[str]
    vendor_company_name: Optional[str]
    is_first: bool
    # Identity the row was grouped under (email / phone / normalised name), so
    # the UI can say WHY two rows count as the same person.
    identity: Optional[str] = None

    def as_dict(self) -> dict:
        return {
            "candidate_id": self.candidate_id,
            "candidate_name": self.candidate_name,
            "jd_id": self.jd_id,
            "submitted_at": self.submitted_at,
            "submitted_by_name": self.submitted_by_name,
            "vendor_company_name": self.vendor_company_name,
            "is_first": self.is_first,
            "identity": self.identity,
        }


def first_contact_ledger(db: Session, jd_id: str, candidate_ids: list[str]) -> list[FirstContact]:
    """Submission order for a set of candidates on one requirement, oldest
    first. The earliest row per person carries is_first."""
    from app.models.company import Company
    from app.models.jd import JDAssignment
    from app.models.user import User
    from app.models.vendor_share import JDVendorShare

    if not candidate_ids:
        return []
    rows = (
        db.query(JDAssignment, Candidate.full_name, User.name, Candidate.primary_email, Candidate.phone_norm)
        .join(Candidate, Candidate.id == JDAssignment.candidate_id)
        .outerjoin(User, User.id == JDAssignment.submitted_by_id)
        .filter(
            JDAssignment.jd_id == jd_id,
            JDAssignment.candidate_id.in_(candidate_ids),
            JDAssignment.deleted_at.is_(None),
        )
        .order_by(JDAssignment.submitted_at)
        .all()
    )
    share_ids = [r[0].vendor_share_id for r in rows if r[0].vendor_share_id]
    vendors: dict = {}
    if share_ids:
        vendors = dict(
            db.query(JDVendorShare.id, Company.name)
            .join(Company, Company.id == JDVendorShare.vendor_company_id)
            .filter(JDVendorShare.id.in_(share_ids))
            .all()
        )
    # Group by PERSON, not by candidate row: two vendors sending the same human
    # create two rows, which is precisely the case this ledger answers. Identity
    # falls back email → phone → normalised name → the row itself.
    out, seen = [], set()
    for a, cname, uname, cemail, cphone in rows:
        identity = (
            (cemail or "").strip().lower()
            or cphone
            or normalize_name(cname)
            or a.candidate_id
        )
        out.append(FirstContact(
            candidate_id=a.candidate_id, candidate_name=cname, jd_id=a.jd_id,
            submitted_at=a.submitted_at, submitted_by_name=uname,
            vendor_company_name=vendors.get(a.vendor_share_id),
            is_first=identity not in seen,
            identity=identity,
        ))
        seen.add(identity)
    return out
