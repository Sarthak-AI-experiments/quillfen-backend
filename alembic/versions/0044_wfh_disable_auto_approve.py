"""Disable auto_approve on WFH leave policies.

WFH requests were being auto-approved at apply time, which meant managers never
saw them in their queue and the applicant got an instant approval email. We
want WFH to follow the same L1 review flow as other leave types, so flip
`auto_approve = false` on every active policy attached to a leave type whose
`kind = 'wfh'`.

Idempotent: only updates rows currently set to true; safe to re-run.

Revision ID: 0044_wfh_disable_auto_approve
Revises: 0043_leave_last_reminder_at
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0044_wfh_disable_auto_approve"
down_revision: Union[str, None] = "0043_leave_last_reminder_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            UPDATE leave_policies
            SET auto_approve = false
            WHERE auto_approve = true
              AND leave_type_id IN (
                  SELECT id FROM leave_types WHERE kind = 'wfh'
              )
            """
        )
    )


def downgrade() -> None:
    # Intentionally a no-op. Re-enabling auto-approve on WFH is a deliberate
    # admin decision and should be done in the Settings UI, not by reversing
    # a migration.
    pass
