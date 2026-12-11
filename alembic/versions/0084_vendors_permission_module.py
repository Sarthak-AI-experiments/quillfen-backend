"""Vendors becomes its own permission module.

Talent → Vendors was gated on `companies`, so anyone who could see clients
could see the vendor directory — and vendor rates are commercially sensitive
in a way client records are not.

Satish, 2026-08-28: "Vendors will be only accessible to Recruiters and
Managers and Admins."

The grants below mirror how each profile already works elsewhere:

  Administrator  everything, scope all
  Manager        everything, scope all (they curate the directory)
  Recruiter      view/create/edit at scope all, NO delete

Recruiter is deliberately `all` rather than the `own` their `companies` grant
uses. Vendors are a shared supply list — every recruiter floats to the same
partners, so scoping by creator would hide most of the directory from most of
the people who need it. Delete stays with Manager/Admin so no one can remove a
vendor out from under the team.

Member and Candidate get nothing, which changes nothing for them: neither has
any `companies` permission today, so neither could reach the page anyway.

Idempotent: skips any (profile, module, action) row that already exists, so a
re-run or a partially-applied state is safe.
"""
from alembic import op
import sqlalchemy as sa
import uuid

revision = "0084_vendors_perm_module"
down_revision = "0083_assignment_vendor_src"
branch_labels = None
depends_on = None

# profile name -> {action: scope}
GRANTS = {
    "Administrator": {"view": "all", "create": "all", "edit": "all", "delete": "all", "export": "all"},
    "Manager":       {"view": "all", "create": "all", "edit": "all", "delete": "all", "export": "all"},
    "Recruiter":     {"view": "all", "create": "all", "edit": "all", "export": "all"},
}


def upgrade() -> None:
    conn = op.get_bind()
    for profile_name, actions in GRANTS.items():
        pid = conn.execute(
            sa.text("SELECT id FROM profiles WHERE name = :n"), {"n": profile_name}
        ).scalar()
        if not pid:
            # A deployment without this profile is legitimate — don't fail the
            # migration over a profile someone renamed.
            continue
        for action, scope in actions.items():
            exists = conn.execute(
                sa.text(
                    "SELECT 1 FROM profile_permissions "
                    "WHERE profile_id = :p AND module = 'vendors' AND action = :a"
                ),
                {"p": pid, "a": action},
            ).scalar()
            if exists:
                continue
            conn.execute(
                sa.text(
                    "INSERT INTO profile_permissions (id, profile_id, module, action, scope) "
                    "VALUES (:i, :p, 'vendors', :a, :s)"
                ),
                {"i": str(uuid.uuid4()), "p": pid, "a": action, "s": scope},
            )


def downgrade() -> None:
    op.execute("DELETE FROM profile_permissions WHERE module = 'vendors'")
