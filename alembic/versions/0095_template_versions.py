"""Keep every version of an edited email template.

Reset restores the registry default, but until now a good edit overwritten by
a worse one was gone — the override table held only the current text. This
keeps the history so an admin can put back what was there before.
"""
from alembic import op
import sqlalchemy as sa

revision = "0095_template_versions"
down_revision = "0094_placement_commissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "email_template_versions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("subject_tmpl", sa.String(), nullable=True),
        sa.Column("heading_tmpl", sa.String(), nullable=True),
        sa.Column("lead_tmpl", sa.String(), nullable=True),
        sa.Column("note_label", sa.String(), nullable=True),
        sa.Column("cta_label", sa.String(), nullable=True),
        # Who replaced this version, and when it stopped being current.
        sa.Column("saved_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("email_tmpl_versions_kind_idx", "email_template_versions", ["kind", "created_at"])


def downgrade() -> None:
    op.drop_index("email_tmpl_versions_kind_idx", table_name="email_template_versions")
    op.drop_table("email_template_versions")
