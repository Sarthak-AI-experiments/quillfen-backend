"""Retention Bonus reads as fixed monthly pay from day one (Satish 2026-09-17), repayable within the retention period."""
from alembic import op
import sqlalchemy as sa

revision = "0150_retention_wording"
down_revision = "0149_letter_ack"
branch_labels = None
depends_on = None

TEXT = ("The variable pay includes a Retention Bonus of {amount_monthly} a month ({amount} a year), paid with your salary from your "
        "date of joining. It is tied to a retention period of {months} months: if you resign or are dismissed for cause before "
        "completing it, the full amount paid to you under the Retention Bonus is repayable and may be recovered from your final settlement.")


def upgrade():
    op.get_bind().execute(sa.text("update salary_components set letter_text=:t, default_cadence='monthly' where code='retention_bonus'"), {"t": TEXT})


def downgrade():
    pass
