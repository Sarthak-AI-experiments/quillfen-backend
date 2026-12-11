"""Trim the Member profile down to self-service access.

The Member profile was seeded with full CRUD+export on 24 of 28 modules at
`own` scope, which lit up the entire sidebar (Leads, Candidates, Clients,
Projects admin, LMS authoring...) for ordinary employees and let them reach
sales/recruitment APIs. `own` scope limited *which rows* they saw, but not
*which modules* they could enter.

This revokes the modules an employee has no business in, and reduces two
reference modules to view-only:

  revoked entirely : leads, companies, candidates, jds, conversions,
                     engagements, interviews, cadences, messages,
                     resume_analyzer, resume_templates, activities
  view-only        : projects (needed for the timesheet project dropdown),
                     holidays (calendar)
  unchanged        : tasks, timesheets, leaves, attendance, meetings,
                     documents, notifications, onboarding, bench, lms

`lms` keeps edit because learner progress and quiz attempts require it; course
authoring is separated by min_scope="team" in lms_courses.py, not by action.

Only rows belonging to the profile literally named "Member" are touched, and
only for the modules listed here — custom profiles are left alone. The
downgrade restores the previous grant.

Revision ID: 0066_member_least_privilege
Revises: 0065_rm_wall_and_location
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0066_member_least_privilege"
down_revision: Union[str, None] = "0065_rm_wall_and_location"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Sales / recruitment / CRM modules an ordinary employee never needs.
REVOKED_MODULES = [
    "leads", "companies", "candidates", "jds", "conversions", "engagements",
    "interviews", "cadences", "messages", "resume_analyzer",
    "resume_templates", "activities",
]

# Reference data members consume but must not modify.
VIEW_ONLY_MODULES = ["projects", "holidays"]

ACTIONS = ["view", "create", "edit", "delete", "export"]


def upgrade() -> None:
    conn = op.get_bind()
    profile_id = conn.execute(
        sa.text("SELECT id FROM profiles WHERE name = 'Member'")
    ).scalar()
    if not profile_id:
        return  # No Member profile in this environment — nothing to do.

    conn.execute(
        sa.text(
            "DELETE FROM profile_permissions "
            "WHERE profile_id = :pid AND module = ANY(:mods)"
        ),
        {"pid": profile_id, "mods": REVOKED_MODULES},
    )
    conn.execute(
        sa.text(
            "DELETE FROM profile_permissions "
            "WHERE profile_id = :pid AND module = ANY(:mods) AND action <> 'view'"
        ),
        {"pid": profile_id, "mods": VIEW_ONLY_MODULES},
    )


def downgrade() -> None:
    conn = op.get_bind()
    profile_id = conn.execute(
        sa.text("SELECT id FROM profiles WHERE name = 'Member'")
    ).scalar()
    if not profile_id:
        return

    for module in REVOKED_MODULES + VIEW_ONLY_MODULES:
        for action in ACTIONS:
            conn.execute(
                sa.text(
                    "INSERT INTO profile_permissions (id, profile_id, module, action, scope) "
                    "SELECT gen_random_uuid()::text, :pid, :module, :action, 'own' "
                    "WHERE NOT EXISTS ("
                    "  SELECT 1 FROM profile_permissions "
                    "  WHERE profile_id = :pid AND module = :module AND action = :action"
                    ")"
                ),
                {"pid": profile_id, "module": module, "action": action},
            )
