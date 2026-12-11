"""Geofences: drawn polygons alongside circles. Additive and idempotent.

geometry_type 'circle' (default — every existing fence) or 'polygon'. A
polygon's vertices live in `polygon` as [[lng, lat], …] (GeoJSON order, one
outer ring, not closed). For polygons the existing latitude/longitude/radius_m
columns hold the enclosing circle, so every circle reader keeps working."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

revision = "0159_geofence_polygons"
down_revision = "0158_geofenced_presence"
branch_labels = None
depends_on = None


def _cols():
    return {c["name"] for c in inspect(op.get_bind()).get_columns("geofences")}


def upgrade():
    cols = _cols()
    if "geometry_type" not in cols:
        op.add_column("geofences", sa.Column("geometry_type", sa.String(16), nullable=False, server_default="circle"))
        op.create_check_constraint("geofences_geometry_type_check", "geofences", "geometry_type IN ('circle','polygon')")
    if "polygon" not in cols:
        op.add_column("geofences", sa.Column("polygon", postgresql.JSONB(), nullable=True))


def downgrade():
    cols = _cols()
    if "polygon" in cols:
        op.drop_column("geofences", "polygon")
    if "geometry_type" in cols:
        op.drop_constraint("geofences_geometry_type_check", "geofences", type_="check")
        op.drop_column("geofences", "geometry_type")
