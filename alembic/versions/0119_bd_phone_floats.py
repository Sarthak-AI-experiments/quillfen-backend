"""Strip the '.0' Excel float artifact from imported phone numbers.

Numeric phone cells came through openpyxl as floats before the parser learned
to cast them — '9266788119.0' is not a number anyone typed.
"""
from alembic import op

revision = "0119_bd_phone_floats"
down_revision = "0118_bd_outreach"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
        UPDATE bd_leads
           SET phone = left(phone, length(phone) - 2)
         WHERE phone ~ '^[0-9 ()+-]+\.0$'
    """)


def downgrade() -> None:
    pass
