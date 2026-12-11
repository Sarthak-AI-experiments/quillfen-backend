"""BD members get own-scope leads access.

A BD member logged in and had no Sales section: their base profile never granted
leads at all — before the scope guards, the sheet was only ever viewed
through the product owner's login, so the gap was invisible. Same mechanism as the BD lead and
the BD head (0126): an additive permission set, so base profiles stay HR's.
Assigned to everyone currently on the lead team; the merge takes the maximum,
so the BD lead's team and the BD head's all grants are unaffected. Future BDs get this
set the moment they're added to the lead team (see users router hook), or via
a real BD Member profile when one is created in the UI.
"""
from alembic import op

revision = "0127_bd_member_grant"
down_revision = "0126_bd_lead_scopes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO permission_sets (id, name, description, created_at, updated_at)
        VALUES ('bd-member-own-leads', 'BD Member — own leads',
                'Sees and edits their own leads on the sheet.', now(), now())
        ON CONFLICT (name) DO NOTHING
    """)
    for action in ("view", "edit"):
        op.execute(f"""
            INSERT INTO permission_set_permissions (id, set_id, module, action, scope)
            SELECT 'bd-member-own-leads-{action}', 'bd-member-own-leads', 'leads', '{action}', 'own'
            WHERE NOT EXISTS (SELECT 1 FROM permission_set_permissions
                               WHERE set_id = 'bd-member-own-leads'
                                 AND module = 'leads' AND action = '{action}')
        """)
    op.execute("""
        INSERT INTO user_permission_sets (user_id, set_id, assigned_at)
        SELECT m.user_id, 'bd-member-own-leads', now()
          FROM bd_team_members m
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    op.execute("DELETE FROM user_permission_sets WHERE set_id = 'bd-member-own-leads'")
    op.execute("DELETE FROM permission_set_permissions WHERE set_id = 'bd-member-own-leads'")
    op.execute("DELETE FROM permission_sets WHERE id = 'bd-member-own-leads'")
