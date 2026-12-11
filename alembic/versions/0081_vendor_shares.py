"""Float requirements to vendors (Phase 1).

jd_vendor_shares: one row per (requirement, vendor) send, holding the SNAPSHOT
of what that vendor was shown — edited title/description and the monthly rate
after our margin. Snapshot rather than reference because the recruiter edits the
text before sending and each vendor may see a different rate.

job_descriptions.budget_monthly / budget_currency: the internal figure margin is
measured against. The existing rate_or_salary stays untouched — it is free-form
("₹25 LPA", "$80/hr") and can't be compared or subtracted.
"""
from alembic import op
import sqlalchemy as sa

revision = "0081_vendor_shares"
down_revision = "0080_company_resume_template"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job_descriptions", sa.Column("budget_monthly", sa.Float(), nullable=True))
    op.add_column("job_descriptions", sa.Column("budget_currency", sa.String(), nullable=True))

    op.create_table(
        "jd_vendor_shares",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("jd_id", sa.String(), sa.ForeignKey("job_descriptions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("vendor_company_id", sa.String(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contact_email", sa.String(), nullable=False),
        sa.Column("contact_name", sa.String(), nullable=True),
        sa.Column("sent_title", sa.String(), nullable=False),
        sa.Column("sent_description", sa.Text(), nullable=True),
        sa.Column("monthly_rate", sa.Float(), nullable=True),
        sa.Column("rate_currency", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="sent"),
        sa.Column("channel", sa.String(), nullable=False, server_default="email"),
        sa.Column("reply_token", sa.String(), nullable=False),
        sa.Column("sent_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("viewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("response_note", sa.Text(), nullable=True),
        sa.Column("profiles_received", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("reply_token", name="jd_vendor_shares_reply_token_key"),
    )
    op.create_index("jd_vendor_shares_jd_idx", "jd_vendor_shares", ["jd_id"])
    op.create_index("jd_vendor_shares_vendor_idx", "jd_vendor_shares", ["vendor_company_id"])
    op.create_index("jd_vendor_shares_token_idx", "jd_vendor_shares", ["reply_token"])


def downgrade() -> None:
    op.drop_index("jd_vendor_shares_token_idx", table_name="jd_vendor_shares")
    op.drop_index("jd_vendor_shares_vendor_idx", table_name="jd_vendor_shares")
    op.drop_index("jd_vendor_shares_jd_idx", table_name="jd_vendor_shares")
    op.drop_table("jd_vendor_shares")
    op.drop_column("job_descriptions", "budget_currency")
    op.drop_column("job_descriptions", "budget_monthly")
