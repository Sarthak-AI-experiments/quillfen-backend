"""Offers — the document HR sends a selected candidate, and the data behind it.

Why these tables exist (Satish, 2026-09-16 — see memory offer-letters-plan):
- Two legal entities issue offers (Acme Software, Noida; Acme Solutions,
  Pune). Everything that differs between them lives on `legal_entities`, so
  the letter template carries no company text.
- Salary is configured the Zoho Payroll way: a global `salary_components`
  master (how each line is computed) composed into per-entity
  `salary_templates`. New components are rows, not code.
- An `offers` row freezes the template it used (`template_snapshot`) and the
  computed annexure, so a later template edit never changes an issued letter.
"""
import uuid

from sqlalchemy import (
    Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, Index,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class LegalEntity(Base):
    __tablename__ = "legal_entities"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code = Column(String(16), nullable=False, unique=True)        # ENT1 | ENT2
    legal_name = Column(String(200), nullable=False)
    short_name = Column(String(80), nullable=False)
    cin = Column(String(32), nullable=True)
    pan = Column(String(16), nullable=True)
    tan = Column(String(16), nullable=True)
    gstin = Column(String(20), nullable=True)
    registered_address = Column(Text, nullable=True)
    office_label = Column(String(40), nullable=True)               # "Corporate Office" | "Pune Office"
    office_address = Column(Text, nullable=True)
    work_locations = Column(JSONB, nullable=False, default=list, server_default="[]")  # [{label, address, kind: office|client}]
    city = Column(String(80), nullable=True)                       # place of posting default
    state = Column(String(80), nullable=True)
    logo_asset = Column(String(120), nullable=True)                # file under templates/legal/assets
    brand_color = Column(String(9), nullable=True)
    signatory_name = Column(String(120), nullable=True)
    signatory_title = Column(String(80), nullable=True)
    hr_email = Column(String(200), nullable=True)
    website = Column(String(200), nullable=True)
    epf_registered = Column(Boolean, nullable=False, default=True)
    offers_enabled = Column(Boolean, nullable=False, default=True)
    default_probation_months = Column(Integer, nullable=False, default=6)
    default_notice_probation_days = Column(Integer, nullable=False, default=30)
    default_notice_days = Column(Integer, nullable=False, default=90)
    default_validity_days = Column(Integer, nullable=False, default=7)
    default_clawback_months = Column(Integer, nullable=False, default=18)
    governing_city = Column(String(80), nullable=True)
    ref_prefix = Column(String(16), nullable=True)                 # ENT2 → OFR/ENT2/2026/001
    documents_checklist = Column(JSONB, nullable=False, default=list, server_default="[]")
    active = Column(Boolean, nullable=False, default=True)
    sort = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class SalaryComponent(Base):
    """One line of a salary structure and how it is computed.

    kind: earning | employer_contribution | deduction | one_time
    calc: fixed_annual | pct_ctc | pct_basic | pct_of | balance | pf_employer | pf_employee
    `part_of_ctc` decides whether the line sits inside the CTC total (Satish
    2026-09-16 keeps Professional Tax inside CTC as today, so a deduction CAN
    be part of CTC). Exactly one `balance` line per template absorbs rounding.
    """
    __tablename__ = "salary_components"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code = Column(String(40), nullable=False, unique=True)
    name = Column(String(120), nullable=False)
    kind = Column(String(24), nullable=False, default="earning")
    calc = Column(String(24), nullable=False, default="fixed_annual")
    value = Column(Float, nullable=True)                           # % or ₹ depending on calc
    ref_code = Column(String(40), nullable=True)                   # for pct_of
    part_of_ctc = Column(Boolean, nullable=False, default=True)
    variable = Column(Boolean, nullable=False, default=False)      # performance-linked, "up to"
    show_when_zero = Column(Boolean, nullable=False, default=False)
    default_cadence = Column(String(20), nullable=True)          # monthly | quarterly | half_yearly | annually | on_completion
    letter_text = Column(Text, nullable=True)                    # sentence in the letter; placeholders {name} {amount} {cadence} {months}
    description = Column(Text, nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    sort = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class SalaryTemplate(Base):
    __tablename__ = "salary_templates"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    entity_id = Column(String, ForeignKey("legal_entities.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(120), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    is_default = Column(Boolean, nullable=False, default=False)
    active = Column(Boolean, nullable=False, default=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    entity = relationship("LegalEntity")
    rows = relationship("SalaryTemplateComponent", cascade="all, delete-orphan",
                        order_by="SalaryTemplateComponent.sort", lazy="selectin")

    __table_args__ = (UniqueConstraint("entity_id", "name", "version", name="salary_templates_entity_name_version_uq"),)


class SalaryTemplateComponent(Base):
    __tablename__ = "salary_template_components"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    template_id = Column(String, ForeignKey("salary_templates.id", ondelete="CASCADE"), nullable=False)
    component_id = Column(String, ForeignKey("salary_components.id", ondelete="RESTRICT"), nullable=False)
    calc_override = Column(String(24), nullable=True)
    value_override = Column(Float, nullable=True)
    sort = Column(Integer, nullable=False, default=0)

    component = relationship("SalaryComponent", lazy="joined")

    __table_args__ = (UniqueConstraint("template_id", "component_id", name="salary_template_components_uq"),)


class Offer(Base):
    """One offer letter. `status`: draft | generated | accepted | declined | expired | withdrawn.
    Phase 1 is generate + download; sending and acceptance links come in Phase 2."""
    __tablename__ = "offers"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    ref_no = Column(String(40), nullable=True, unique=True)
    version = Column(Integer, nullable=False, default=1)
    supersedes_id = Column(String, ForeignKey("offers.id", ondelete="SET NULL"), nullable=True)
    status = Column(String(16), nullable=False, default="draft")

    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="RESTRICT"), nullable=False)
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True)
    deployment_id = Column(String, ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True)
    entity_id = Column(String, ForeignKey("legal_entities.id", ondelete="RESTRICT"), nullable=False)
    template_id = Column(String, ForeignKey("salary_templates.id", ondelete="SET NULL"), nullable=True)
    template_snapshot = Column(JSONB, nullable=True)               # rows as computed-against

    designation = Column(String(120), nullable=False)
    department = Column(String(120), nullable=True)
    reporting_manager = Column(String(120), nullable=True)
    place_of_posting = Column(String(120), nullable=True)
    work_location = Column(JSONB, nullable=True)                   # {label, address, kind: office|client|remote}
    employment_type = Column(String(16), nullable=False, default="permanent")   # permanent | fixed_term
    fixed_term_end = Column(Date, nullable=True)
    joining_date = Column(Date, nullable=False)
    validity_date = Column(Date, nullable=False)
    probation_months = Column(Integer, nullable=False, default=6)
    notice_probation_days = Column(Integer, nullable=False, default=30)
    notice_days = Column(Integer, nullable=False, default=90)
    deputation = Column(Boolean, nullable=False, default=True)

    ctc_annual = Column(Integer, nullable=False)
    epf = Column(Boolean, nullable=False, default=True)
    # [{"code": "retention_bonus", "name": "Retention Bonus", "amount": 100000, "cadence": "annually", "basis": "..."}]
    variable_components = Column(JSONB, nullable=False, default=list, server_default="[]")
    # {"amount": 60000, "schedule": "split", "installments": 3, "payouts": [{"date": "2026-10-31", "amount": 20000}], "clawback_months": 12}
    joining_bonus = Column(JSONB, nullable=True)
    annexure = Column(JSONB, nullable=True)                        # engine output, frozen at generate
    letter_note = Column(Text, nullable=True)                      # optional line HR adds to the letter
    # particulars for the Employment Agreement (Annexure A): {father_name, date_of_birth, address, phone, onboarding_months, lock_in_months}
    agreement = Column(JSONB, nullable=True)
    # approval before generate (Phase 2c) — null | pending | approved | rejected
    approval_status = Column(String(16), nullable=True)
    approval_requested_at = Column(DateTime(timezone=True), nullable=True)
    approval_requested_by_id = Column(String, nullable=True)
    approved_by_id = Column(String, nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    approval_note = Column(Text, nullable=True)

    pdf_s3_key = Column(String, nullable=True)
    generated_at = Column(DateTime(timezone=True), nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)    # accepted / declined / withdrawn
    # Phase 2 — sent to the candidate with an accept/decline link
    sent_at = Column(DateTime(timezone=True), nullable=True)
    sent_to = Column(String(200), nullable=True)
    accept_token_hash = Column(String(64), nullable=True)
    accept_token_expires_at = Column(DateTime(timezone=True), nullable=True)
    opened_at = Column(DateTime(timezone=True), nullable=True)
    response = Column(JSONB, nullable=True)          # {decision, typed_name, email, at, ip, user_agent}
    otp_hash = Column(String(64), nullable=True)
    otp_expires_at = Column(DateTime(timezone=True), nullable=True)
    otp_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    last_reminder_at = Column(DateTime(timezone=True), nullable=True)
    decision_note = Column(Text, nullable=True)
    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("offers_candidate_idx", "candidate_id"),
        Index("offers_status_idx", "status"),
        Index("offers_entity_created_idx", "entity_id", "created_at"),
    )
