"""Flip offer_letter_ours + bgv_consent to inapp_signable=true.

The seed change in this PR turns both into Jinja-rendered signable docs
(HR fills the form, server renders, candidate counter-signs in-app). The
seed function only inserts new rows; existing environments already have
these codes with the old flags, so we update them here.

  • offer_letter_ours: outbound=false, inapp_signable=true, multi_file=false.
    Old behaviour was outbound (HR uploads, candidate re-uploads signed copy).
  • bgv_consent: inapp_signable=true, multi_file=false.
    Old behaviour was a plain candidate upload.

Revision ID: 0032_offer_bgv_signable
Revises: 0031_signing_inputs
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0032_offer_bgv_signable"
down_revision: Union[str, None] = "0031_signing_inputs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE onboarding_doc_templates "
        "SET inapp_signable = true, outbound = false, multi_file = false, "
        "    updated_at = NOW() "
        "WHERE code = 'offer_letter_ours'"
    )
    op.execute(
        "UPDATE onboarding_doc_templates "
        "SET inapp_signable = true, multi_file = false, updated_at = NOW() "
        "WHERE code = 'bgv_consent'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE onboarding_doc_templates "
        "SET inapp_signable = false, outbound = true, updated_at = NOW() "
        "WHERE code = 'offer_letter_ours'"
    )
    op.execute(
        "UPDATE onboarding_doc_templates "
        "SET inapp_signable = false, multi_file = true, updated_at = NOW() "
        "WHERE code = 'bgv_consent'"
    )
