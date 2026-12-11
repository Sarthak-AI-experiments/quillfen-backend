"""Geofenced attendance: geofences, presence_events, presence_days, and the
assigned office fence on users (GF-01/02, brief §4). Additive only — no
existing table changes shape except one nullable column. Idempotent."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

revision = "0158_geofenced_presence"
down_revision = "0157_performance_variable"
branch_labels = None
depends_on = None


def _tables():
    return set(inspect(op.get_bind()).get_table_names())


def _user_cols():
    return {c["name"] for c in inspect(op.get_bind()).get_columns("users")}


def upgrade():
    tables = _tables()
    if "geofences" not in tables:
        op.create_table(
            "geofences",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("radius_m", sa.Integer(), nullable=False),
            sa.Column("address", sa.Text(), nullable=True),
            sa.Column("timezone", sa.String(64), nullable=False, server_default="Asia/Kolkata"),
            sa.Column("client_id", sa.String(), sa.ForeignKey("companies.id", ondelete="SET NULL"), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("created_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.CheckConstraint("kind IN ('office','client_site')", name="geofences_kind_check"),
            sa.CheckConstraint("radius_m >= 100", name="geofences_radius_min"),
        )
        op.create_index("geofences_active_idx", "geofences", ["active"])
        op.create_index("geofences_kind_client_idx", "geofences", ["kind", "client_id"])

    if "presence_events" not in tables:
        op.create_table(
            "presence_events",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("geofence_id", sa.String(), sa.ForeignKey("geofences.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("event_type", sa.String(8), nullable=False),
            sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("accuracy_m", sa.Integer(), nullable=True),
            sa.Column("source", sa.String(16), nullable=False, server_default="auto"),
            sa.Column("is_mock", sa.Boolean(), nullable=True),
            sa.Column("discarded_reason", sa.Text(), nullable=True),
            sa.Column("device_id", sa.String(128), nullable=True),
            sa.Column("app_version", sa.String(32), nullable=True),
            sa.CheckConstraint("event_type IN ('enter','exit')", name="presence_events_type_check"),
        )
        op.create_index("presence_events_user_occurred_idx", "presence_events", ["user_id", "occurred_at"])
        op.create_index("presence_events_fence_occurred_idx", "presence_events", ["geofence_id", "occurred_at"])

    if "presence_days" not in tables:
        op.create_table(
            "presence_days",
            sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("day", sa.Date(), primary_key=True),
            sa.Column("geofence_id", sa.String(), sa.ForeignKey("geofences.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("first_enter_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_exit_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("minutes_inside", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("crossings", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("confidence", sa.String(12), nullable=False),
            sa.Column("confidence_reasons", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
            sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.CheckConstraint("confidence IN ('high','partial','unreliable')", name="presence_days_confidence_check"),
        )
        op.create_index("presence_days_day_idx", "presence_days", ["day"])

    if "office_geofence_id" not in _user_cols():
        op.add_column("users", sa.Column(
            "office_geofence_id", sa.String(),
            sa.ForeignKey("geofences.id", ondelete="SET NULL", name="users_office_geofence_fk"),
            nullable=True,
        ))


def downgrade():
    if "office_geofence_id" in _user_cols():
        op.drop_constraint("users_office_geofence_fk", "users", type_="foreignkey")
        op.drop_column("users", "office_geofence_id")
    tables = _tables()
    for t in ("presence_days", "presence_events", "geofences"):
        if t in tables:
            op.drop_table(t)
