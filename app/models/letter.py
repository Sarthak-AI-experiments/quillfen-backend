"""HR letters after the offer: appointment, increment, relieving, experience —
plus the compensation record they read from and write to.

One table for all four kinds: the kind-specific facts live in `payload`
(shape per kind is documented in services/letters.py). Letters that carry
pay (appointment, increment) freeze an annexure and write a
compensation_record on generation; relieving and experience never hold a
pay figure (content standard 2026-09-16).
"""
import uuid

from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB

from app.database import Base


class Letter(Base):
    __tablename__ = "letters"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    kind = Column(String(20), nullable=False)                      # appointment | increment | relieving | experience
    ref_no = Column(String(40), nullable=True, unique=True)        # APT/ENT2/2026/001 · IL/… · RL/… · EL/…
    status = Column(String(16), nullable=False, default="draft")   # draft | generated
    entity_id = Column(String, ForeignKey("legal_entities.id"), nullable=False)
    subject_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)        # employee
    subject_candidate_id = Column(String, ForeignKey("candidates.id", ondelete="SET NULL"), nullable=True)  # joiner (appointment)
    subject_name = Column(String(200), nullable=False)
    subject_email = Column(String(200), nullable=True)
    employee_code = Column(String(40), nullable=True)
    offer_id = Column(String, ForeignKey("offers.id", ondelete="SET NULL"), nullable=True)
    letter_date = Column(Date, nullable=True)                      # printed date; defaults to generation day
    payload = Column(JSONB, nullable=False, default=dict, server_default="{}")
    annexure = Column(JSONB, nullable=True)                        # appointment / increment only
    template_snapshot = Column(JSONB, nullable=True)
    pdf_s3_key = Column(String, nullable=True)
    # approval before generate (Phase 2c) — null | pending | approved | rejected
    approval_status = Column(String(16), nullable=True)
    approval_requested_at = Column(DateTime(timezone=True), nullable=True)
    approval_requested_by_id = Column(String, nullable=True)
    approved_by_id = Column(String, nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    approval_note = Column(Text, nullable=True)
    generated_at = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)        # manual email to the employee
    sent_to = Column(String(200), nullable=True)
    # acknowledgement link (appointment: accept · increment: acknowledge), same construction as the offer link
    ack_token_hash = Column(String(64), nullable=True)
    ack_token_expires_at = Column(DateTime(timezone=True), nullable=True)
    opened_at = Column(DateTime(timezone=True), nullable=True)
    acknowledged_at = Column(DateTime(timezone=True), nullable=True)
    ack_response = Column(JSONB, nullable=True)                     # {typed_name, email, at, ip, user_agent}
    otp_hash = Column(String(64), nullable=True)
    otp_expires_at = Column(DateTime(timezone=True), nullable=True)
    otp_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("letters_kind_created_idx", "kind", "created_at"),
        Index("letters_subject_user_idx", "subject_user_id"),
    )


class CompensationRecord(Base):
    """What a person is paid from a date — written by appointment and increment
    letters, read by the next increment letter as the 'old CTC'."""
    __tablename__ = "compensation_records"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    entity_id = Column(String, ForeignKey("legal_entities.id"), nullable=False)
    subject_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    subject_candidate_id = Column(String, ForeignKey("candidates.id", ondelete="SET NULL"), nullable=True)
    subject_name = Column(String(200), nullable=False)
    effective_date = Column(Date, nullable=False)
    designation = Column(String(120), nullable=True)
    ctc_annual = Column(Integer, nullable=False)
    variable_annual = Column(Integer, nullable=False, default=0, server_default="0")
    epf = Column(Boolean, nullable=False, default=True, server_default="true")
    annexure = Column(JSONB, nullable=True)
    template_snapshot = Column(JSONB, nullable=True)
    source_kind = Column(String(20), nullable=False)               # appointment | increment
    letter_id = Column(String, ForeignKey("letters.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("comp_records_user_eff_idx", "subject_user_id", "effective_date"),
        Index("comp_records_cand_eff_idx", "subject_candidate_id", "effective_date"),
    )
