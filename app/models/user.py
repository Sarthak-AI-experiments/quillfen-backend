import uuid
from sqlalchemy import (
    Column, String, Boolean, DateTime, Date, Integer, Index, ForeignKey, Text,
    CheckConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    email = Column(String, nullable=False, unique=True)
    password_hash = Column(String, nullable=False)
    name = Column(String, nullable=False)
    profile_id = Column(String, ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    manager_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    secondary_manager_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Touched by authenticated activity (throttled) — who actually uses the app.
    last_seen_at = Column(DateTime(timezone=True), nullable=True)
    # light | dark | auto — a person's preference, so it follows them across devices.
    theme_pref = Column(String(8), nullable=False, default="auto", server_default="auto")
    gender = Column(String, nullable=True)        # male | female | other (null = unspecified)
    hire_date = Column(Date, nullable=True)
    # HR employee code — continues the Zoho People series (9 digits); assigned by the appointment letter or typed by HR
    employee_code = Column(String(40), nullable=True, unique=True)
    # Attendance is derived from daily timesheet notes. Roles that never write notes (management, accounts,
    # housekeeping) are marked not tracked so they read as 'not tracked', never 'absent' (Satish 2026-09-19).
    attendance_tracked = Column(Boolean, nullable=False, default=True, server_default="true")
    # Geofenced attendance (GF-01): the office fence this person reports to. Client-site
    # fences come from their active deployments instead (GF-02). Null = no office fence.
    office_geofence_id = Column(String, ForeignKey("geofences.id", ondelete="SET NULL"), nullable=True)
    # Confidential SOW one-time code (services/sow_access.py)
    sow_code_hash = Column(String(64), nullable=True)
    sow_code_expires_at = Column(DateTime(timezone=True), nullable=True)
    sow_code_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    exit_date = Column(Date, nullable=True)  # set when employment ends; informational + drives offboarding flow
    probation_days = Column(Integer, nullable=True)  # if set, paid leave during probation is blocked
    # Internal training/readiness pool. Distinct from external candidates on the
    # bench (those live in BenchEntry).

    # ---------------------------------------------------------------
    # People-module additions (migration 0047). See PEOPLE-MODULE-SPEC.md.
    # ---------------------------------------------------------------
    # Lifecycle stage drives which views the user appears in + which actions
    # are allowed. Values:
    #   candidate | onboarding | active | offboarding | alumni
    #   | rejected | withdrawn | dropped | terminated
    lifecycle_stage = Column(String, nullable=False, default="active",
                             server_default="active")
    stage_changed_at = Column(DateTime(timezone=True), nullable=True)
    designation = Column(String(120), nullable=True)        # display text, written through from designation_id
    department = Column(String(80), nullable=True)          # display text, written through from department_id
    department_id = Column(String, ForeignKey("departments.id", ondelete="SET NULL"), nullable=True)
    designation_id = Column(String, ForeignKey("designations.id", ondelete="SET NULL"), nullable=True)
    location = Column(String(120), nullable=True)           # RM-editable work location / city
    phone = Column(String(20), nullable=True)               # permanent contact phone
    linkedin_url = Column(String(300), nullable=True)       # completes the outreach signature
    date_of_birth = Column(Date, nullable=True)
    # Aadhaar + PAN encrypted at rest via app.services.identity_crypto.
    # Never persist plaintext; never expose without an audit-logged decrypt.
    aadhaar_enc = Column(Text, nullable=True)
    pan_enc = Column(Text, nullable=True)
    onboarding_completed_at = Column(DateTime(timezone=True), nullable=True)
    exit_reason = Column(String(60), nullable=True)
    # ---------------------------------------------------------------

    # Per-kind notification preferences. Shape: {"<kind>": {"in_app": bool, "email": bool}}.
    # Missing kinds → defaults to in_app=True, email follows the caller's `also_email` flag.
    notification_prefs = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("users_email_idx", "email"),
        Index("users_manager_id_idx", "manager_id"),
        Index("users_secondary_manager_id_idx", "secondary_manager_id"),
        Index("users_profile_id_idx", "profile_id"),
        Index("users_lifecycle_stage_idx", "lifecycle_stage"),
        Index("users_department_idx", "department"),
        Index("users_location_idx", "location"),
    )


# Canonical education-slot values. The user-facing form has exactly these four
# rows so onboarding captures a person's full education history at a glance
# without inviting a free-for-all list.
EDUCATION_SLOTS = ("ssc", "hsc", "ug", "pg")


class EducationRecord(Base):
    """One row per (user_id, slot). Slot ∈ {ssc, hsc, ug, pg}.

    - ssc → 10th standard
    - hsc → 12th standard
    - ug  → undergraduate (Bachelor's)
    - pg  → postgraduate (Master's, PhD, etc.)

    The unique index on (user_id, slot) means the form upserts rather than
    creating duplicates. Document upload (e.g. degree certificate) is
    optional and reuses the existing onboarding_documents table.
    """
    __tablename__ = "education_records"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    slot = Column(String(8), nullable=False)  # ssc | hsc | ug | pg
    institution = Column(String(200), nullable=True)
    board_or_university = Column(String(200), nullable=True)
    degree = Column(String(120), nullable=True)         # e.g. "B.Tech CSE"
    field_of_study = Column(String(120), nullable=True)
    start_year = Column(Integer, nullable=True)
    end_year = Column(Integer, nullable=True)
    grade = Column(String(60), nullable=True)           # "8.5 CGPA", "76 %", etc
    document_id = Column(
        String,
        ForeignKey("onboarding_documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "slot IN ('ssc','hsc','ug','pg')",
            name="education_records_slot_check",
        ),
        Index(
            "education_records_user_slot_uniq",
            "user_id",
            "slot",
            unique=True,
        ),
    )


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token = Column(String, nullable=False, unique=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("refresh_tokens_user_id_idx", "user_id"),
        Index("refresh_tokens_token_idx", "token"),
    )


class UserInviteToken(Base):
    """Single-use sign-up token sent in the welcome email when an admin creates
    a CRM user with `send_invite=true`. The user row already exists with a
    random temp password; the token lets them set their own password from a
    public page."""
    __tablename__ = "user_invite_tokens"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token = Column(String, nullable=False, unique=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    consumed_at = Column(DateTime(timezone=True), nullable=True)
    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("user_invite_tokens_token_idx", "token"),
        Index("user_invite_tokens_user_idx", "user_id"),
    )
