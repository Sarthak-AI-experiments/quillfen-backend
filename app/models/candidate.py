import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, Integer, Boolean, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Candidate(Base):
    __tablename__ = "candidates"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    # Set when this candidate was cloned from an employee (People ->
    # Resources). Provenance, not sync: a one-time copy that remembers who.
    user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    full_name = Column(String, nullable=False)
    primary_email = Column(String, nullable=True)
    primary_phone = Column(String, nullable=True)
    # Last 10 digits of primary_phone, kept in step by normalize_phone(). The
    # raw column can't match across vendors ("+91 98765 43210" vs "9876543210").
    phone_norm = Column(String, nullable=True)
    # A partner's own id for this person (the /api/v1 caller's key — LEJC
    # sends their account email). Matched before email and phone.
    external_id = Column(String, nullable=True, index=True)
    current_title = Column(String, nullable=True)
    current_company = Column(String, nullable=True)
    location = Column(String, nullable=True)
    # Bench-relevant profile fields (also editable from candidate or resume parser).
    tech_stack = Column(JSONB, nullable=True)        # list[str]
    expertise = Column(String, nullable=True)        # e.g. "backend", "data engineering"
    years_of_experience = Column(Integer, nullable=True)

    status = Column(String, nullable=False, default="active")  # active|on_hold|placed|rejected|withdrawn
    # Sourcing class: 'V' = Vendor (sourced via a 3rd-party vendor), 'MR' =
    # Managed Resource (our own bench/employee). Null = unclassified.
    candidate_type = Column(String, nullable=True)  # 'V' | 'MR' | null
    # When type='V' (Vendor), which vendor company sourced this candidate.
    vendor_company_id = Column(String, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    # Kept warm for future roles after a rejection — surfaced in the talent pool.
    talent_pool = Column(Boolean, nullable=False, default=False, server_default="false")
    source = Column(String, nullable=True)
    notes = Column(Text, nullable=True)
    tags = Column(JSONB, nullable=True)

    resume_document_id = Column(String, ForeignKey("documents.id"), nullable=True)
    owner_id = Column(String, ForeignKey("users.id"), nullable=True)
    created_by = Column(String, ForeignKey("users.id"), nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("candidates_user_id_uniq", "user_id", unique=True,
              postgresql_where=text("user_id IS NOT NULL")),
        Index("candidates_owner_id_idx", "owner_id"),
        Index("candidates_status_idx", "status"),
        Index("candidates_talent_pool_idx", "talent_pool"),
        Index("candidates_vendor_company_idx", "vendor_company_id"),
        Index("candidates_created_at_idx", "created_at"),
        Index("candidates_full_name_idx", "full_name"),
        Index("candidates_primary_email_idx", "primary_email"),
        Index("candidates_phone_norm_idx", "phone_norm"),
        Index("candidates_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
        Index("candidates_tags_gin_idx", "tags", postgresql_using="gin"),
    )


class CandidateEngagement(Base):
    __tablename__ = "candidate_engagements"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False)
    company_id = Column(String, ForeignKey("companies.id"), nullable=False)
    engagement_type = Column(String, nullable=False)  # 'vendor_submission'|'client_pursuit'|'placement'
    role_title = Column(String, nullable=True)
    status = Column(String, nullable=False, default="active")  # active|paused|closed
    started_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    notes = Column(Text, nullable=True)
    created_by = Column(String, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("engagements_candidate_idx", "candidate_id"),
        Index("engagements_company_idx", "company_id"),
        Index("engagements_type_idx", "engagement_type"),
    )


# phone_norm stays in step with primary_phone automatically: there are four
# write paths (manual, vendor portal, analyser attach, import) and any of them
# could forget. Set-on-write beats remembering.
from sqlalchemy import event as _event  # noqa: E402


def _sync_phone_norm(_mapper, _conn, target: "Candidate") -> None:
    from app.services.candidate_duplicates import normalize_phone
    target.phone_norm = normalize_phone(target.primary_phone)


_event.listen(Candidate, "before_insert", _sync_phone_norm)
_event.listen(Candidate, "before_update", _sync_phone_norm)
