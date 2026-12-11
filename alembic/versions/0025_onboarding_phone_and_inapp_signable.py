"""onboardings.phone + doc_templates.{inapp_signable, signing_template_s3_key}

Phase 1 of the onboarding hardening:
  • `onboardings.phone` — contact phone captured at invite time. Lives here
    (not on `users`) because it is hire-specific contact info, not the user's
    permanent profile phone.
  • `onboarding_doc_templates.inapp_signable` — true when the template is
    signed in-app via the signature pad (Phase 2). Defaults false so existing
    rows keep their current behaviour.
  • `onboarding_doc_templates.signing_template_s3_key` — S3 key of the unsigned
    template PDF the candidate is presented with. Only meaningful when
    inapp_signable=true.

Revision ID: 0025_onb_phone_signable
Revises: 0024_user_notification_prefs

NOTE: the revision id is intentionally short — alembic_version.version_num is
varchar(32) on this DB. The previous, longer id ("0025_onboarding_phone_and_
inapp_signable") overflowed the column and aborted every migration after.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0025_onb_phone_signable"
down_revision: Union[str, None] = "0024_user_notification_prefs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "onboardings",
        sa.Column("phone", sa.String(), nullable=True),
    )
    op.add_column(
        "onboarding_doc_templates",
        sa.Column(
            "inapp_signable",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "onboarding_doc_templates",
        sa.Column("signing_template_s3_key", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("onboarding_doc_templates", "signing_template_s3_key")
    op.drop_column("onboarding_doc_templates", "inapp_signable")
    op.drop_column("onboardings", "phone")
