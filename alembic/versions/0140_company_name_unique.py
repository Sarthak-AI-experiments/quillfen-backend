"""Companies: one live name per type; Recruiter keeps clients read-only.

Production carried two "Appinventiv" clients (2026-09-16). A Recruiter with
`companies.view = own` could not see the unowned original while raising
requirements and created a second one; 14 requirements ended up split. The
duplicate was merged by hand before this migration.

1. Partial unique index on (company_type, lower(btrim(name))) for live rows —
   the API answers 409 first (app/services/company_names.py); the index is
   the guarantee against races and scripts.
2. Recruiter profile: `companies` view -> all, create/edit/delete/export ->
   none. Until now vendor routes also demanded `companies`, so Recruiters had
   to hold client write grants to work vendors. The router now resolves the
   module by company type (vendors -> `vendors`, clients -> `companies`), so
   the client grants can go — and view widens to `all` so recruiters see
   every client when they link a requirement (the reason the duplicate was
   born). Manager and Administrator are untouched.

Refuses to run while live duplicates exist — merge them first.
"""
import uuid

from alembic import op
import sqlalchemy as sa

revision = "0140_company_name_unique"
down_revision = "0139_offers_terms"
branch_labels = None
depends_on = None

RECRUITER_COMPANIES = {"view": "all", "create": "none", "edit": "none", "delete": "none", "export": "none"}


def upgrade() -> None:
    conn = op.get_bind()
    dups = conn.execute(sa.text(
        "SELECT company_type, lower(btrim(name)) AS key, count(*) AS n FROM companies "
        "WHERE deleted_at IS NULL GROUP BY 1, 2 HAVING count(*) > 1"
    )).fetchall()
    if dups:
        listing = ", ".join(f"{t} '{k}' x{n}" for t, k, n in dups)
        raise RuntimeError(f"Live duplicate company names must be merged before 0140: {listing}")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS companies_type_name_ci_uniq "
        "ON companies (company_type, lower(btrim(name))) WHERE deleted_at IS NULL"
    )

    pid = conn.execute(sa.text("SELECT id FROM profiles WHERE name = 'Recruiter'")).scalar()
    if not pid:
        return  # a deployment without the system Recruiter profile is legitimate
    for action, scope in RECRUITER_COMPANIES.items():
        updated = conn.execute(sa.text(
            "UPDATE profile_permissions SET scope = :s "
            "WHERE profile_id = :p AND module = 'companies' AND action = :a"
        ), {"s": scope, "p": pid, "a": action}).rowcount
        if not updated:
            conn.execute(sa.text(
                "INSERT INTO profile_permissions (id, profile_id, module, action, scope) "
                "VALUES (:i, :p, 'companies', :a, :s)"
            ), {"i": str(uuid.uuid4()), "p": pid, "a": action, "s": scope})


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS companies_type_name_ci_uniq")
    # The Recruiter grants are not restored: the old 'own' write grants only
    # existed to reach vendor routes, which the router no longer requires.
