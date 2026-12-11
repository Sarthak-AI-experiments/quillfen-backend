"""onboarding_signatures audit table

Phase 2 of onboarding hardening: in-app signing. One row per signing event
holding the typed name, the drawn signature PNG s3 key, the hash of the
unsigned + signed PDF (tamper-evident), and audit metadata (signer IP, UA,
timestamp). The signed PDF itself is also written as an OnboardingDocument
so the existing review/download endpoints just work — `document_id` links
the two.

Revision ID: 0026_onboarding_signatures
Revises: 0025_onb_phone_signable
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0026_onboarding_signatures"
down_revision: Union[str, None] = "0025_onb_phone_signable"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "onboarding_signatures",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("onboarding_id", sa.String(),
                  sa.ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("template_id", sa.String(),
                  sa.ForeignKey("onboarding_doc_templates.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("document_id", sa.String(),
                  sa.ForeignKey("onboarding_documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("signer_user_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("typed_name", sa.String(), nullable=False),
        sa.Column("signature_png_s3_key", sa.String(), nullable=True),
        sa.Column("unsigned_pdf_sha256", sa.String(), nullable=True),
        sa.Column("signed_pdf_sha256", sa.String(), nullable=False),
        sa.Column("signed_pdf_s3_key", sa.String(), nullable=False),
        sa.Column("signer_ip", sa.String(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("signed_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )
    op.create_index("onboarding_signatures_onb_idx", "onboarding_signatures", ["onboarding_id"])
    op.create_index("onboarding_signatures_template_idx", "onboarding_signatures", ["template_id"])
    op.create_index("onboarding_signatures_signer_idx", "onboarding_signatures", ["signer_user_id"])


def downgrade() -> None:
    op.drop_index("onboarding_signatures_signer_idx", table_name="onboarding_signatures")
    op.drop_index("onboarding_signatures_template_idx", table_name="onboarding_signatures")
    op.drop_index("onboarding_signatures_onb_idx", table_name="onboarding_signatures")
    op.drop_table("onboarding_signatures")
