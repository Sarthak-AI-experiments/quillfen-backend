"""Deployment check-ins + RM owner; retire the self-report feedback tables.

The RM team writes periodic check-ins ON the deployment (both origins).
resource_feedback (deployed people self-reporting weekly — 0 rows ever) and
client_holidays (never used) are dropped; the downgrade recreates them
faithfully, indexes included.
"""
import sqlalchemy as sa
from alembic import op

revision = "0106_deployment_checkins"
down_revision = "0105_report_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("deployments", sa.Column("rm_owner_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "deployments_rm_owner_id_fkey", "deployments", "users",
        ["rm_owner_id"], ["id"], ondelete="SET NULL",
    )

    op.create_table(
        "deployment_checkins",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("deployment_id", sa.String(),
                  sa.ForeignKey("deployments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("health", sa.String(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("checkin_date", sa.Date(), nullable=False,
                  server_default=sa.text("CURRENT_DATE")),
        sa.Column("created_by_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    op.create_index("deployment_checkins_deployment_idx", "deployment_checkins",
                    ["deployment_id", "created_at"])
    op.create_index("deployment_checkins_health_idx", "deployment_checkins",
                    ["health", "created_at"])

    op.drop_table("resource_feedback")
    op.drop_table("client_holidays")


def downgrade() -> None:
    # Recreate exactly what upgrade dropped — from the deleted
    # app/models/deployed.py definitions, indexes included.
    op.create_table(
        "client_holidays",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("company_id", sa.String(),
                  sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("holiday_date", sa.Date(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("created_by_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    op.create_index("client_holidays_company_date_idx", "client_holidays",
                    ["company_id", "holiday_date"])
    op.create_index("client_holidays_user_date_idx", "client_holidays",
                    ["user_id", "holiday_date"])

    op.create_table(
        "resource_feedback",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=True),
        sa.Column("category", sa.String(), nullable=False, server_default="other"),
        sa.Column("severity", sa.String(), nullable=False, server_default="info"),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("ops_reviewer_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("ops_notes", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    op.create_index("resource_feedback_user_idx", "resource_feedback",
                    ["user_id", "created_at"])
    op.create_index("resource_feedback_severity_idx", "resource_feedback",
                    ["severity", "created_at"])
    op.create_index("resource_feedback_reviewed_idx", "resource_feedback",
                    ["ops_reviewer_id", "reviewed_at"])

    op.drop_index("deployment_checkins_health_idx", table_name="deployment_checkins")
    op.drop_index("deployment_checkins_deployment_idx", table_name="deployment_checkins")
    op.drop_table("deployment_checkins")

    op.drop_constraint("deployments_rm_owner_id_fkey", "deployments", type_="foreignkey")
    op.drop_column("deployments", "rm_owner_id")
