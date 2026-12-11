"""Agreement templates get a draft/published state.

Satish, 2026-08-29: editing should be an override on the UI, with versions kept
internally so someone can revert — and versions should exist only for PUBLISHED
templates, not for drafts.

So: one draft per kind that saving overwrites (no version churn while someone
is mid-sentence), and publishing mints a numbered version. Only published rows
are ever `active`, because a half-finished edit must never be what a vendor
receives.

Existing rows were all uploaded and in use, so they backfill to 'published' —
which is what they are.
"""
from alembic import op
import sqlalchemy as sa

revision = "0096_template_draft_state"
down_revision = "0095_template_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agreement_templates",
        sa.Column("state", sa.String(), nullable=False, server_default="published"),
    )
    op.create_index(
        "agreement_templates_state_idx", "agreement_templates", ["kind", "state"]
    )
    # Everything that exists today was uploaded and is in use.
    op.execute("UPDATE agreement_templates SET state = 'published'")


def downgrade() -> None:
    # Drafts have no meaning without the column, and an active draft would be a
    # published template that nobody approved. Drop them rather than promote.
    op.execute("DELETE FROM agreement_templates WHERE state = 'draft'")
    op.drop_index("agreement_templates_state_idx", table_name="agreement_templates")
    op.drop_column("agreement_templates", "state")
