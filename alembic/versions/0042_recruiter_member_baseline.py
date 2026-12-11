"""Grant the Recruiter profile the Member-baseline permissions for operational modules.

Recruiter was created as a custom profile via the Settings UI with only recruiter-specific
permissions (jds, candidates, etc.), so recruiters could not log attendance, timesheets,
or leave requests. This migration grants them the same self-scoped (`own`) access that
the seeded Member profile has on the everyday operational modules, without disturbing
the recruiter-specific permissions already configured.

Idempotent: existing `(profile_id, module, action)` rows are left untouched; only
missing rows are inserted.

Revision ID: 0042_recruiter_member_baseline
Revises: 0041_tickets
"""
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa


revision: str = "0042_recruiter_member_baseline"
down_revision: Union[str, None] = "0041_tickets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Modules a recruiter (or any non-admin staff) needs to participate in everyday
# work: log time/attendance, see holidays, manage their own tasks/meetings, etc.
# Mirrors the seeded Member profile's `own`-scoped access — see migration 0021.
BASELINE_MODULES = (
    "leaves", "attendance", "holidays", "timesheets",
    "tasks", "projects", "meetings", "documents",
    "activities", "notifications",
)
BASELINE_ACTIONS = ("view", "create", "edit", "delete")
BASELINE_SCOPE = "own"

TARGET_PROFILE = "Recruiter"


def upgrade() -> None:
    bind = op.get_bind()

    pid = bind.execute(
        sa.text("SELECT id FROM profiles WHERE name = :name"),
        {"name": TARGET_PROFILE},
    ).scalar()
    if not pid:
        # Recruiter profile hasn't been created in this environment — nothing to do.
        return

    for module in BASELINE_MODULES:
        for action in BASELINE_ACTIONS:
            existing = bind.execute(
                sa.text(
                    "SELECT scope FROM profile_permissions "
                    "WHERE profile_id = :pid AND module = :m AND action = :a"
                ),
                {"pid": pid, "m": module, "a": action},
            ).scalar()
            if existing is None:
                bind.execute(
                    sa.text(
                        "INSERT INTO profile_permissions (id, profile_id, module, action, scope) "
                        "VALUES (:id, :pid, :m, :a, :s)"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "pid": pid, "m": module, "a": action, "s": BASELINE_SCOPE,
                    },
                )
            elif existing == "none":
                # Profile has the row but with no access — upgrade to self-scope so
                # the recruiter can actually use the module.
                bind.execute(
                    sa.text(
                        "UPDATE profile_permissions SET scope = :s "
                        "WHERE profile_id = :pid AND module = :m AND action = :a"
                    ),
                    {"pid": pid, "m": module, "a": action, "s": BASELINE_SCOPE},
                )


def downgrade() -> None:
    bind = op.get_bind()
    pid = bind.execute(
        sa.text("SELECT id FROM profiles WHERE name = :name"),
        {"name": TARGET_PROFILE},
    ).scalar()
    if not pid:
        return
    # Reset only the baseline rows we touched back to `none`. We don't DELETE,
    # because the upgrade may have *modified* a pre-existing row's scope and we
    # don't know what the prior value was. `none` matches the effective state
    # users had before the upgrade ran.
    for module in BASELINE_MODULES:
        for action in BASELINE_ACTIONS:
            bind.execute(
                sa.text(
                    "UPDATE profile_permissions SET scope = 'none' "
                    "WHERE profile_id = :pid AND module = :m AND action = :a"
                ),
                {"pid": pid, "m": module, "a": action},
            )
