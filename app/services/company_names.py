"""One live company per (type, name).

Case- and whitespace-insensitive: "Appinventiv", "appinventiv " and
"APPINVENTIV" are the same client. The DB enforces the same rule with a
partial unique index (migration 0140) so a race cannot slip a second row in;
this helper exists so every creation path answers with a clear 409 instead.

Why (2026-09-16): production carried two Appinventiv clients — a Recruiter
with `companies.view = own` could not see the unowned original when raising
requirements and created another. Fourteen requirements ended up split
across the pair.
"""
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.company import Company


def normalize_name(name: Optional[str]) -> str:
    return " ".join((name or "").split()).lower()


def find_same_name(db: Session, company_type: str, name: Optional[str],
                   exclude_id: Optional[str] = None) -> Optional[Company]:
    """The live company of this type carrying the same name, if any."""
    key = normalize_name(name)
    if not key:
        return None
    q = db.query(Company).filter(
        Company.company_type == company_type,
        Company.deleted_at.is_(None),
        func.lower(func.regexp_replace(func.btrim(Company.name), r"\s+", " ", "g")) == key,
    )
    if exclude_id:
        q = q.filter(Company.id != exclude_id)
    return q.first()


def same_name_message(company_type: str, existing: Company) -> str:
    kind = "vendor" if company_type == "vendor" else "client"
    return f"A {kind} named \u201c{existing.name}\u201d already exists — open it instead of creating a duplicate."
