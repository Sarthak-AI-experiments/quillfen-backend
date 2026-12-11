"""Monthly work reports: tables + the `work_reports` permission module.

One report per employee per month, generated from Timesheets, Requirements,
Deployments and the AI Screener (services/work_reports.py). Nothing in those
modules changes — this only adds two tables and the grants.

Grants (how each action is read by routers/work_reports.py):

  view    own = my reports · team = mine + my reports' · all = everyone
  create  generate / refresh reports for the people in that scope
  edit    own = submit my report · team/all = approve or reject the reports
          of people in scope (never your own)
  export  download (Excel / print)

  Administrator  all (the profile bypasses checks anyway; rows are for the matrix)
  Manager        team — approves their direct reports, like timesheets
  Candidate      nothing
  everyone else  own — sees and submits only their own report

Idempotent: skips (profile, module, action) rows that already exist.

Revision note: main's head is 0159; staging also carries 0160–0162 (geofence
presence). If those reach main first, re-parent this onto 0162.
"""
import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0160_monthly_work_reports"
down_revision = "0159_geofence_polygons"
branch_labels = None
depends_on = None

ALL = {"view": "all", "create": "all", "edit": "all", "delete": "all", "export": "all"}
TEAM = {"view": "team", "create": "team", "edit": "team", "export": "team"}
OWN = {"view": "own", "create": "own", "edit": "own", "export": "own"}


def upgrade() -> None:
    op.create_table(
        "monthly_work_reports",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="generated"),
        sa.Column("data", JSONB(), nullable=False, server_default="{}"),
        sa.Column("activity_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("issue_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("partial", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("generated_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("generation_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("employee_note", sa.Text(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("monthly_work_reports_user_month_uniq", "monthly_work_reports", ["user_id", "month"], unique=True)
    op.create_index("monthly_work_reports_month_status_idx", "monthly_work_reports", ["month", "status"])

    op.create_table(
        "monthly_work_report_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("report_id", sa.String(), sa.ForeignKey("monthly_work_reports.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("from_status", sa.String(), nullable=True),
        sa.Column("to_status", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("monthly_work_report_events_report_idx", "monthly_work_report_events", ["report_id", "created_at"])

    conn = op.get_bind()
    for pid, name in conn.execute(sa.text("SELECT id, name FROM profiles")).fetchall():
        if name == "Candidate":
            continue
        grants = ALL if name == "Administrator" else TEAM if name == "Manager" else OWN
        for action, scope in grants.items():
            exists = conn.execute(
                sa.text("SELECT 1 FROM profile_permissions WHERE profile_id = :p AND module = 'work_reports' AND action = :a"),
                {"p": pid, "a": action},
            ).scalar()
            if exists:
                continue
            conn.execute(
                sa.text("INSERT INTO profile_permissions (id, profile_id, module, action, scope) "
                        "VALUES (:i, :p, 'work_reports', :a, :s)"),
                {"i": str(uuid.uuid4()), "p": pid, "a": action, "s": scope},
            )


def downgrade() -> None:
    op.execute("DELETE FROM permission_set_permissions WHERE module = 'work_reports'")
    op.execute("DELETE FROM profile_permissions WHERE module = 'work_reports'")
    op.drop_index("monthly_work_report_events_report_idx", table_name="monthly_work_report_events")
    op.drop_table("monthly_work_report_events")
    op.drop_index("monthly_work_reports_month_status_idx", table_name="monthly_work_reports")
    op.drop_index("monthly_work_reports_user_month_uniq", table_name="monthly_work_reports")
    op.drop_table("monthly_work_reports")
