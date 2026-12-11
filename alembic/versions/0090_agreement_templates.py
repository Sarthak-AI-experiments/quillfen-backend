"""Admin-managed blank NDA / MSA / SOW templates.

Mirrors resume_templates: a metadata row plus the .docx in S3, rendered through
the same docxtpl path. Admin-uploaded rather than embedded in the repo because
these are legal documents that get revised, and legal should not need a deploy
to change a clause.
"""
from alembic import op
import sqlalchemy as sa

revision = "0090_agreement_templates"
down_revision = "0089_email_audience"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agreement_templates",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("s3_key", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column(
            "uploaded_by_id", sa.String(),
            sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "agreement_templates_kind_active_idx", "agreement_templates", ["kind", "active"]
    )


def downgrade() -> None:
    op.drop_index("agreement_templates_kind_active_idx", table_name="agreement_templates")
    op.drop_table("agreement_templates")
