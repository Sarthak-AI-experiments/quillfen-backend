"""Deployments: payroll (in_house | vendor); vendor_company_id becomes optional.

Team feedback 2026-09-16: a resource is either on Acme payroll or a vendor's;
when it is a vendor's, the vendor name shows. Existing rows all came through a
vendor company, so they backfill to 'vendor'.
"""
from alembic import op
import sqlalchemy as sa

revision = "0146_deployment_payroll"
down_revision = "0145_letters_send"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade():
    if not _has_column("deployments", "payroll"):
        op.add_column("deployments", sa.Column("payroll", sa.String(16), nullable=False, server_default="vendor"))
    op.alter_column("deployments", "vendor_company_id", existing_type=sa.String(), nullable=True)


def downgrade():
    op.alter_column("deployments", "vendor_company_id", existing_type=sa.String(), nullable=False)
    op.drop_column("deployments", "payroll")
