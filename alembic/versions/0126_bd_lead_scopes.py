"""Lead visibility roles: the BD lead sees their juniors, the BD head sees everything.

Grants ride PERMISSION SETS (additive overlays), not profile edits — base
profiles stay whatever HR manages, and these two named grants raise only the
leads scope. Team scope means self + direct/secondary reports, so the second
statement wires the juniors to the BD lead as secondary manager where no link to him
exists yet — without touching an existing primary manager (that's HR's data).
Idempotent throughout: fixed ids, ON CONFLICT, guarded updates.
"""
from alembic import op

revision = "0126_bd_lead_scopes"
down_revision = "0125_bench_remark_lint"
branch_labels = None
depends_on = None

_RAVI = "(SELECT id FROM users WHERE active AND lower(email) = 'bd@example.com' LIMIT 1)"
_SATYAM = "(SELECT id FROM users WHERE active AND lower(name) LIKE 'satyam%' LIMIT 1)"


def upgrade() -> None:
    for set_id, name, desc, scope, user_sql in (
        ("bd-manager-team-leads", "BD Manager — team leads",
         "Sees and edits the leads of their direct and secondary reports.", "team", _RAVI),
        ("bd-head-all-leads", "BD Head — all leads",
         "Sees and edits every lead on the sheet.", "all", _SATYAM),
    ):
        op.execute(f"""
            INSERT INTO permission_sets (id, name, description, created_at, updated_at)
            VALUES ('{set_id}', '{name}', '{desc}', now(), now())
            ON CONFLICT (name) DO NOTHING
        """)
        for action in ("view", "edit"):
            op.execute(f"""
                INSERT INTO permission_set_permissions (id, set_id, module, action, scope)
                SELECT '{set_id}-{action}', '{set_id}', 'leads', '{action}', '{scope}'
                WHERE NOT EXISTS (SELECT 1 FROM permission_set_permissions
                                   WHERE set_id = '{set_id}' AND module = 'leads' AND action = '{action}')
            """)
        op.execute(f"""
            INSERT INTO user_permission_sets (user_id, set_id, assigned_at)
            SELECT {user_sql}, '{set_id}', now()
            WHERE {user_sql} IS NOT NULL
            ON CONFLICT DO NOTHING
        """)

    # Team scope is only as real as the org links: juniors on the lead team
    # who have no management link to the BD lead get him as SECONDARY manager —
    # never overwriting a primary, and never touching the BD lead or the BD head.
    op.execute(f"""
        UPDATE users u
           SET secondary_manager_id = {_RAVI}
         WHERE u.id IN (SELECT user_id FROM bd_team_members)
           AND u.secondary_manager_id IS NULL
           AND (u.manager_id IS DISTINCT FROM {_RAVI})
           AND u.id IS DISTINCT FROM {_RAVI}
           AND u.id IS DISTINCT FROM {_SATYAM}
           AND {_RAVI} IS NOT NULL
    """)


def downgrade() -> None:
    op.execute("DELETE FROM user_permission_sets WHERE set_id IN ('bd-manager-team-leads','bd-head-all-leads')")
    op.execute("DELETE FROM permission_set_permissions WHERE set_id IN ('bd-manager-team-leads','bd-head-all-leads')")
    op.execute("DELETE FROM permission_sets WHERE id IN ('bd-manager-team-leads','bd-head-all-leads')")
