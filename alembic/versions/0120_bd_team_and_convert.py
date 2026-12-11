"""Lead Team page, convert-to-client, module settings.

- bd_team_members: the explicit tab list, seeded from the Business Development
  department (explicit beats derived once a department label drifts).
- bd_leads.converted_company_id: a lead that became a client keeps its row —
  the sheet is the history — with a link to the company it became.
- bd_settings: org-wide module settings (highlight colours first).
"""
from alembic import op
import sqlalchemy as sa

revision = "0120_bd_team_and_convert"
down_revision = "0119_bd_phone_floats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bd_leads", sa.Column(
        "converted_company_id", sa.String(),
        sa.ForeignKey("companies.id", ondelete="SET NULL"), nullable=True))
    op.create_table(
        "bd_team_members",
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("added_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_table(
        "bd_settings",
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    # Seed the tab list from the department that has been driving it.
    op.execute("""
        INSERT INTO bd_team_members (user_id)
        SELECT u.id FROM users u
        JOIN departments d ON d.id = u.department_id
        WHERE u.active AND d.name ILIKE 'business dev%'
        ON CONFLICT (user_id) DO NOTHING
    """)


def downgrade() -> None:
    op.drop_table("bd_settings")
    op.drop_table("bd_team_members")
    op.drop_column("bd_leads", "converted_company_id")
