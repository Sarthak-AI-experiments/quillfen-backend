"""Pydantic schemas for the unified People module.

A Person is a User row + lifecycle stage + (optionally) an Onboarding row +
(optionally) education_records. The schemas here are the wire shape used by
the new /people endpoints; they live alongside the existing user.py and
onboarding.py schemas rather than replacing them so existing consumers keep
working unchanged.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, EmailStr, Field


LifecycleStage = Literal[
    "candidate",
    "onboarding",
    "active",
    "offboarding",
    "alumni",
    "rejected",
    "withdrawn",
    "dropped",
    "terminated",
]

ExitReason = Literal[
    "voluntary",
    "involuntary",
    "retirement",
    "end_of_contract",
]

# The four canonical education milestones we capture. The form has one row
# per slot; consumers don't add ad-hoc rows.
EducationSlot = Literal["ssc", "hsc", "ug", "pg"]


# ---------------------------------------------------------------------------
# Education sub-resource
# ---------------------------------------------------------------------------


class EducationIn(BaseModel):
    """Payload for upserting one education slot."""
    institution: Optional[str] = Field(default=None, max_length=200)
    board_or_university: Optional[str] = Field(default=None, max_length=200)
    degree: Optional[str] = Field(default=None, max_length=120)
    field_of_study: Optional[str] = Field(default=None, max_length=120)
    start_year: Optional[int] = Field(default=None, ge=1900, le=2100)
    end_year: Optional[int] = Field(default=None, ge=1900, le=2100)
    grade: Optional[str] = Field(default=None, max_length=60)
    document_id: Optional[str] = None


class EducationOut(EducationIn):
    id: str
    user_id: str
    slot: EducationSlot
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Person create + read
# ---------------------------------------------------------------------------


class PersonCreate(BaseModel):
    """Unified invite payload.

    This single endpoint replaces the historical split of "invite a candidate"
    (POST /onboarding/invite) and "create a CRM user" (POST /users). The
    backend:
      1. Creates the User row with lifecycle_stage='onboarding' (or 'active'
         if `skip_onboarding=true`).
      2. Creates an Onboarding row if applicable.
      3. Encrypts + stores aadhaar/pan if provided.
      4. Upserts education slots if provided.
      5. Sends the welcome email (unless `send_invite=false`).
    """
    # Core identity
    email: EmailStr
    name: str = Field(min_length=1, max_length=120)

    # Employment context (lands on User immediately)
    designation: Optional[str] = Field(default=None, max_length=120)
    department_id: Optional[str] = None
    designation_id: Optional[str] = None
    department: Optional[str] = Field(default=None, max_length=80)
    location: Optional[str] = Field(default=None, max_length=120)
    phone: Optional[str] = Field(default=None, max_length=20)
    date_of_birth: Optional[date] = None
    gender: Optional[Literal["male", "female", "other"]] = None
    hire_date: Optional[date] = None

    # Access (only honoured when the caller has the right permission)
    profile_id: Optional[str] = None
    manager_id: Optional[str] = None
    secondary_manager_id: Optional[str] = None

    # Sensitive identity — encrypted at rest before write
    aadhaar: Optional[str] = Field(
        default=None,
        description="12-digit Aadhaar number (any spacing/hyphens are stripped).",
    )
    pan: Optional[str] = Field(
        default=None,
        description="10-char PAN (e.g. ABCDE1234F).",
    )

    # Education (all four slots optional; sent ones get upserted)
    ssc: Optional[EducationIn] = None
    hsc: Optional[EducationIn] = None
    ug: Optional[EducationIn] = None
    pg: Optional[EducationIn] = None

    # Onboarding behaviour
    skip_onboarding: bool = Field(
        default=False,
        description=(
            "Set true when you're adding an already-active employee whose "
            "onboarding happened off-platform (e.g. a backfill import). "
            "Defaults false: a candidate flow is started."
        ),
    )
    role_title: Optional[str] = Field(
        default=None,
        max_length=120,
        description="Role for the candidate, e.g. 'SDE 1'. If omitted, falls "
                    "back to `designation`. Only relevant when "
                    "skip_onboarding=false.",
    )
    send_invite: bool = Field(
        default=True,
        description="Send the welcome email with the password-set link.",
    )
    project_ids: list[str] = Field(
        default_factory=list,
        description="Projects the person is placed on at creation, so their first timesheet is not empty.",
    )


class PersonPatch(BaseModel):
    """Editable subset of the Person record.

    All fields optional. None means "don't touch"; empty string means "clear".
    """
    name: Optional[str] = Field(default=None, max_length=120)
    designation: Optional[str] = Field(default=None, max_length=120)
    department_id: Optional[str] = None
    designation_id: Optional[str] = None
    department: Optional[str] = Field(default=None, max_length=80)
    location: Optional[str] = Field(default=None, max_length=120)
    phone: Optional[str] = Field(default=None, max_length=20)
    date_of_birth: Optional[date] = None
    gender: Optional[Literal["male", "female", "other"]] = None
    hire_date: Optional[date] = None
    attendance_tracked: Optional[bool] = None
    profile_id: Optional[str] = None
    manager_id: Optional[str] = None
    secondary_manager_id: Optional[str] = None
    aadhaar: Optional[str] = None    # supply to overwrite; null leaves as-is
    pan: Optional[str] = None
    exit_reason: Optional[ExitReason] = None
    exit_date: Optional[date] = None


class StageTransition(BaseModel):
    """Move a person through their lifecycle."""
    to: LifecycleStage
    reason: Optional[str] = Field(default=None, max_length=240)
    # For active → offboarding: capture the planned last day
    exit_date: Optional[date] = None
    exit_reason: Optional[ExitReason] = None


class PersonOut(BaseModel):
    """Read shape. Aadhaar + PAN come back masked unless the caller passed
    ?unmask=true AND has the users:identity:read permission (which is
    audit-logged on the endpoint side)."""
    id: str
    email: str
    name: str
    active: bool
    attendance_tracked: bool = True

    lifecycle_stage: LifecycleStage
    stage_changed_at: Optional[datetime] = None

    designation: Optional[str] = None
    department: Optional[str] = None
    location: Optional[str] = None
    phone: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    hire_date: Optional[date] = None
    onboarding_completed_at: Optional[datetime] = None
    exit_date: Optional[date] = None
    exit_reason: Optional[str] = None

    # Active project engagements, derived from project_members (read-only).
    current_projects: List[str] = Field(default_factory=list)

    profile_id: Optional[str] = None
    manager_id: Optional[str] = None
    secondary_manager_id: Optional[str] = None

    # Either fully masked ("XXXX-XXXX-1234") or full plaintext depending on
    # `unmask`. Never the ciphertext.
    aadhaar: Optional[str] = None
    pan: Optional[str] = None
    aadhaar_present: bool = False
    pan_present: bool = False

    education: dict[EducationSlot, Optional[EducationOut]] = Field(
        default_factory=lambda: {"ssc": None, "hsc": None, "ug": None, "pg": None}
    )

    created_at: datetime
    updated_at: datetime


class PersonListItem(BaseModel):
    """Compact row for the People list view."""
    id: str
    email: str
    name: str
    active: bool
    lifecycle_stage: LifecycleStage
    designation: Optional[str] = None
    department: Optional[str] = None
    location: Optional[str] = None
    manager_id: Optional[str] = None
    secondary_manager_id: Optional[str] = None
    hire_date: Optional[date] = None
    last_seen_at: Optional[datetime] = None


class PersonList(BaseModel):
    rows: list[PersonListItem]
    total: int


class PersonOnboardingRef(BaseModel):
    """Returned by POST /people/{id}/onboarding — the person's document
    container. `created` is True only when this call created the row."""
    onboarding_id: str
    status: str
    created: bool
