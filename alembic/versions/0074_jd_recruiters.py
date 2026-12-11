"""jd co-recruiters — additional recruiters working a requirement.

The primary recruiter stays on job_descriptions.assigned_to_user_id
(single association unchanged); this table holds the extras.
"""
from alembic import op
import sqlalchemy as sa

revision = "0074_jd_recruiters"
down_revision = "0073_notification_studio"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "jd_recruiters",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("jd_id", sa.String(), sa.ForeignKey("job_descriptions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("added_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("jd_id", "user_id", name="jd_recruiters_uniq"),
    )
    op.create_index("jd_recruiters_jd_idx", "jd_recruiters", ["jd_id"])
    op.create_index("jd_recruiters_user_idx", "jd_recruiters", ["user_id"])


def downgrade() -> None:
    op.drop_index("jd_recruiters_user_idx", table_name="jd_recruiters")
    op.drop_index("jd_recruiters_jd_idx", table_name="jd_recruiters")
    op.drop_table("jd_recruiters")
