"""Let a queued email carry attachments.

The payroll digest pastes its CSV into the message body because the outbox
had no way to carry a file. send_email() already supports attachments (its
Raw path); this closes the gap for queued mail.

Attachments are stored as a reference, not bytes: {name, s3_key, content_type}.
Putting a megabyte CSV inside a row that gets retried on failure would bloat
the table and the WAL, and the file is already durable in S3.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0092_outbox_attachments"
down_revision = "0091_vendor_custom_templates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "email_outbox",
        sa.Column("attachments", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("email_outbox", "attachments")
