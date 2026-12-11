"""People-module foundation: extend users + add education_records.

Lays the data plumbing for the unified People module described in
PEOPLE-MODULE-SPEC.md. The UI consolidation happens in a follow-up; this
migration only changes the schema so endpoints can start writing to it.

Columns added to `users`:
  - lifecycle_stage     : candidate | onboarding | active | offboarding | alumni
                          | rejected | withdrawn | dropped | terminated
                          Backfilled from existing onboarding rows.
  - stage_changed_at    : timestamp of the last stage change
  - designation         : e.g. "SDE 2", "Sr. Manager"
  - department          : e.g. "Engineering", "Sales"
  - phone               : permanent contact phone (separate from onboarding.phone
                          which captures the hire-time number)
  - date_of_birth       : DOB for HR purposes
  - aadhaar_enc         : Fernet-encrypted Aadhaar number (TEXT, base64)
  - pan_enc             : Fernet-encrypted PAN
  - onboarding_completed_at
  - exit_date
  - exit_reason         : voluntary | involuntary | retirement | end_of_contract

New table `education_records`:
  - One row per (user_id, slot) where slot ∈ {ssc, hsc, ug, pg}.
  - Captures the four canonical milestones (10th, 12th, Undergrad, Postgrad).
  - The (user_id, slot) pair is unique so the form can upsert.

Revision ID: 0047_people_foundation
Revises: 0046_seed_canonical_leave_types
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0047_people_foundation"
down_revision: Union[str, None] = "0046_seed_canonical_leave_types"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # users: new columns
    # ------------------------------------------------------------------
    op.add_column(
        "users",
        sa.Column(
            "lifecycle_stage",
            sa.String(),
            nullable=False,
            server_default="active",
        ),
    )
    op.add_column("users", sa.Column("stage_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("designation", sa.String(120), nullable=True))
    op.add_column("users", sa.Column("department", sa.String(80), nullable=True))
    op.add_column("users", sa.Column("phone", sa.String(20), nullable=True))
    op.add_column("users", sa.Column("date_of_birth", sa.Date(), nullable=True))
    # Encrypted-at-rest identity values. Stored as Fernet-encoded text.
    op.add_column("users", sa.Column("aadhaar_enc", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("pan_enc", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("onboarding_completed_at", sa.DateTime(timezone=True), nullable=True))
    # users.exit_date already exists on the model (see 0042_recruiter_member_baseline).
    op.add_column("users", sa.Column("exit_reason", sa.String(60), nullable=True))

    op.create_index("users_lifecycle_stage_idx", "users", ["lifecycle_stage"])
    op.create_index("users_department_idx", "users", ["department"])

    # ------------------------------------------------------------------
    # Backfill lifecycle_stage from existing onboarding rows.
    # Anyone with an in-progress onboarding becomes lifecycle_stage='onboarding'.
    # Everyone else stays at the default 'active'.
    # ------------------------------------------------------------------
    op.execute(
        """
        UPDATE users u
        SET lifecycle_stage = 'onboarding'
        FROM onboardings o
        WHERE o.candidate_user_id = u.id
          AND o.status NOT IN ('completed', 'rejected', 'withdrawn')
        """
    )
    # Anyone whose onboarding is completed → 'active' (which is the default,
    # but make it explicit for clarity).
    op.execute(
        """
        UPDATE users u
        SET lifecycle_stage = 'active',
            onboarding_completed_at = o.updated_at
        FROM onboardings o
        WHERE o.candidate_user_id = u.id
          AND o.status = 'completed'
          AND u.lifecycle_stage = 'active'
        """
    )

    # ------------------------------------------------------------------
    # education_records: one row per (user_id, slot)
    # ------------------------------------------------------------------
    op.create_table(
        "education_records",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # The four canonical slots. Constrained at the app layer + via the
        # unique index below; CHECK constraint also enforces it at DB level.
        sa.Column("slot", sa.String(8), nullable=False),  # ssc | hsc | ug | pg
        sa.Column("institution", sa.String(200), nullable=True),
        sa.Column("board_or_university", sa.String(200), nullable=True),
        sa.Column("degree", sa.String(120), nullable=True),     # e.g. "B.Tech CSE"
        sa.Column("field_of_study", sa.String(120), nullable=True),
        sa.Column("start_year", sa.Integer(), nullable=True),
        sa.Column("end_year", sa.Integer(), nullable=True),
        sa.Column("grade", sa.String(60), nullable=True),       # "8.5 CGPA", "76 %", etc
        sa.Column(
            "document_id",
            sa.String(),
            sa.ForeignKey("onboarding_documents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "slot IN ('ssc','hsc','ug','pg')",
            name="education_records_slot_check",
        ),
    )
    op.create_index(
        "education_records_user_slot_uniq",
        "education_records",
        ["user_id", "slot"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("education_records_user_slot_uniq", table_name="education_records")
    op.drop_table("education_records")

    op.drop_index("users_department_idx", table_name="users")
    op.drop_index("users_lifecycle_stage_idx", table_name="users")

    op.drop_column("users", "exit_reason")
    op.drop_column("users", "onboarding_completed_at")
    op.drop_column("users", "pan_enc")
    op.drop_column("users", "aadhaar_enc")
    op.drop_column("users", "date_of_birth")
    op.drop_column("users", "phone")
    op.drop_column("users", "department")
    op.drop_column("users", "designation")
    op.drop_column("users", "stage_changed_at")
    op.drop_column("users", "lifecycle_stage")
