import uuid
from sqlalchemy import Column, String, Text, DateTime, Float, ForeignKey, Index, Integer, CheckConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Company(Base):
    __tablename__ = "companies"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    company_type = Column(String, nullable=False)  # 'vendor' | 'client'

    name = Column(String, nullable=False)
    website = Column(String, nullable=True)

    # Account (sales) fields.
    industry = Column(String, nullable=True)
    segment = Column(String, nullable=True)  # MNC|GCC|Enterprise|MidMarket
    hq_location = Column(String, nullable=True)

    primary_email = Column(String, nullable=True)
    primary_phone = Column(String, nullable=True)
    address = Column(String, nullable=True)
    city = Column(String, nullable=True)
    state = Column(String, nullable=True)
    country = Column(String, nullable=True)

    status = Column(String, nullable=False, default="active")  # active|inactive|prospect
    notes = Column(Text, nullable=True)
    tags = Column(JSONB, nullable=True)

    # Vendor profile (used when company_type='vendor'). SPOC = single point of
    # contact; the L1-L3 escalation matrix lives in company_contacts.
    spoc_name = Column(String, nullable=True)
    spoc_email = Column(String, nullable=True)
    spoc_phone = Column(String, nullable=True)
    linkedin_url = Column(String, nullable=True)
    priority = Column(String, nullable=True)  # 'A' | 'B' | 'C'

    # ── Vendor commercial terms (vendors only; null on clients/leads) ────────
    # Two vendor models with different economics (Satish, 2026-08-29):
    #   staffing    — supplies their own employee as a contractor, billed
    #                 MONTHLY for as long as the deployment runs. Needs a SOW
    #                 per deployment.
    #   recruitment — places a candidate onto Acme payroll for a ONE-TIME
    #                 commission. No SOW, no ongoing billing.
    # A vendor may do both, so this is not exclusive in practice — it sets the
    # default the placement flow branches on.
    vendor_type = Column(String, nullable=True)  # 'staffing' | 'recruitment' | 'both'
    # Invoice payment window. Varies per vendor; 45 days is the house norm and
    # is what the SOW template states.
    payment_terms_days = Column(Integer, nullable=True)
    # One field on purpose (Satish: "I dont want to complecate it"): the value
    # is a percentage OR a flat amount, and commission_unit says which.
    commission_value = Column(Float, nullable=True)
    commission_unit = Column(String, nullable=True)  # 'percent' | 'amount'

    # Which analyser HTML template this client's resumes are built with. Set
    # once per client; the analyser auto-selects it when a requirement for
    # this client is linked, falling back to the house template.
    resume_template_code = Column(String, nullable=True)

    owner_id = Column(String, ForeignKey("users.id"), nullable=True)
    created_by = Column(String, ForeignKey("users.id"), nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "segment IS NULL OR segment IN ('MNC','GCC','Enterprise','MidMarket')",
            name="companies_segment_check",
        ),
        Index("companies_company_type_idx", "company_type"),
        Index("companies_owner_id_idx", "owner_id"),
        Index("companies_segment_idx", "segment"),
        Index("companies_status_idx", "status"),
        Index("companies_created_at_idx", "created_at"),
        Index("companies_name_idx", "name"),
        Index("companies_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
        Index("companies_tags_gin_idx", "tags", postgresql_using="gin"),
        Index("companies_priority_idx", "priority"),
        # One live company per (type, name), case/space-insensitive — see
        # app/services/company_names.py for the 409 the API answers with.
        Index(
            "companies_type_name_ci_uniq", "company_type", text("lower(btrim(name))"),
            unique=True, postgresql_where=text("deleted_at IS NULL"),
        ),
    )


class CompanyContact(Base):
    """A contact at a company. Two flavours share this table:

    - Escalation matrix (vendor): `level` in L1/L2/L3 forms the contact matrix —
      L1 is the day-to-day contact, L3 the highest escalation. One per level
      (partial unique on company_id+level where level IS NOT NULL).
    - Sales contact: `level` is NULL; carries the richer sales fields
      (designation, timezone, role_in_deal). Email is unique per company.
    """
    __tablename__ = "company_contacts"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    company_id = Column(String, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    level = Column(String, nullable=True)  # 'L1' | 'L2' | 'L3' (NULL for sales contacts)
    name = Column(String, nullable=True)
    email = Column(String, nullable=True)
    phone = Column(String, nullable=True)
    title = Column(String, nullable=True)

    # Sales-contact fields (Phase 1 sales-cycle feature set).
    full_name = Column(String, nullable=True)
    designation = Column(String, nullable=True)
    linkedin_url = Column(String, nullable=True)
    timezone = Column(String, nullable=True)  # IANA tz, e.g. "Asia/Kolkata"
    role_in_deal = Column(String, nullable=True)  # decision_maker|influencer|gatekeeper

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "role_in_deal IS NULL OR role_in_deal IN "
            "('decision_maker','influencer','gatekeeper')",
            name="company_contacts_role_in_deal_check",
        ),
        Index("company_contacts_company_idx", "company_id"),
        Index(
            "company_contacts_company_level_uniq", "company_id", "level",
            unique=True, postgresql_where=text("level IS NOT NULL"),
        ),
        Index(
            "company_contacts_company_email_uniq", "company_id", text("lower(email)"),
            unique=True, postgresql_where=text("email IS NOT NULL"),
        ),
    )
