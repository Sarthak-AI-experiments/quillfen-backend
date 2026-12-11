"""Reduce the Member profile to the actions its user journey actually needs.

0066 removed whole modules a normal employee has no business in. This goes a
level deeper: on the modules that remain, Member still had full
create/edit/delete/export, which grants writes no self-service screen performs
(e.g. exporting attendance, deleting onboarding records).

Derived by auditing what each endpoint in the member journey requires:

  tasks       view create edit delete  own-task CRUD (all guarded at `own`)
  meetings    view create edit delete  own meetings
  leaves      view create edit         apply = create, withdraw/cancel = edit
  documents   view create edit         upload; no delete endpoint exists
  bench       view create edit         weekly update; delete/export are manager
  timesheets  view edit                GET /timesheets/me + save/submit
  onboarding  view edit                own docs/KYC; create = HR invite
  lms         view                     nav + browsing published courses; every
                                       learner endpoint (progress, attempts,
                                       self-enroll, certificates) authenticates
                                       with get_current_user and checks
                                       enrollment ownership itself, and all
                                       require("lms", ...) calls are min_scope
                                       team (authoring/reporting)
  projects    view                     timesheet project dropdown
  holidays    view                     holiday calendar

Revoked entirely:
  attendance      appears only in permissions_registry.py — no endpoint or UI
                  references it; the "My Leave" page gates on `leaves`
  notifications   the notifications router authenticates with get_current_user
                  and scopes by user_id; nothing gates on the module

Only the profile literally named "Member" is touched. Downgrade restores the
post-0066 grant.

Revision ID: 0067_member_action_least_priv
Revises: 0066_member_least_privilege
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0067_member_action_least_priv"
down_revision: Union[str, None] = "0066_member_least_privilege"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# The complete set of (module, action) pairs a Member may hold. Anything else
# on the Member profile is removed.
ALLOWED: dict[str, list[str]] = {
    "tasks":      ["view", "create", "edit", "delete"],
    "meetings":   ["view", "create", "edit", "delete"],
    "leaves":     ["view", "create", "edit"],
    "documents":  ["view", "create", "edit"],
    "bench":      ["view", "create", "edit"],
    "timesheets": ["view", "edit"],
    "onboarding": ["view", "edit"],
    "lms":        ["view"],
    "projects":   ["view"],
    "holidays":   ["view"],
}

# State established by 0066, restored on downgrade.
_PREV_FULL = [
    "tasks", "meetings", "leaves", "documents", "bench", "timesheets",
    "onboarding", "lms", "attendance", "notifications",
]
_PREV_VIEW_ONLY = ["projects", "holidays"]
_ACTIONS = ["view", "create", "edit", "delete", "export"]


def _member_profile_id(conn):
    return conn.execute(sa.text("SELECT id FROM profiles WHERE name = 'Member'")).scalar()


def upgrade() -> None:
    conn = op.get_bind()
    pid = _member_profile_id(conn)
    if not pid:
        return

    rows = conn.execute(
        sa.text("SELECT module, action FROM profile_permissions WHERE profile_id = :pid"),
        {"pid": pid},
    ).fetchall()

    stale = [(m, a) for (m, a) in rows if a not in ALLOWED.get(m, [])]
    for module, action in stale:
        conn.execute(
            sa.text(
                "DELETE FROM profile_permissions "
                "WHERE profile_id = :pid AND module = :module AND action = :action"
            ),
            {"pid": pid, "module": module, "action": action},
        )


def downgrade() -> None:
    conn = op.get_bind()
    pid = _member_profile_id(conn)
    if not pid:
        return

    def grant(module: str, action: str) -> None:
        conn.execute(
            sa.text(
                "INSERT INTO profile_permissions (id, profile_id, module, action, scope) "
                "SELECT gen_random_uuid()::text, :pid, :module, :action, 'own' "
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM profile_permissions "
                "  WHERE profile_id = :pid AND module = :module AND action = :action"
                ")"
            ),
            {"pid": pid, "module": module, "action": action},
        )

    for module in _PREV_FULL:
        for action in _ACTIONS:
            grant(module, action)
    for module in _PREV_VIEW_ONLY:
        grant(module, "view")
