"""Geofenced attendance — fences, crossings and the per-day rollup.

Implementation brief: "Geofenced attendance — implementation brief" (GF-nn /
T-nn ids are quoted from it). The one load-bearing choice (§4, GF-15): we store
boundary CROSSINGS — "entered Indore HQ at 09:14" — never a location trail.
presence_events therefore carries no latitude/longitude on purpose.

Presence is EVIDENCE for the attendance day, never a verdict (GF-04/GF-05):
nothing here writes attendance_days.
"""
import uuid

from sqlalchemy import (
    Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text,
    CheckConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


GEOFENCE_KINDS = ("office", "client_site")
PRESENCE_EVENT_TYPES = ("enter", "exit")
PRESENCE_SOURCES = ("auto", "manual")
PRESENCE_CONFIDENCE = ("high", "partial", "unreliable")


class Geofence(Base):
    """A registered area: a circle, or a drawn polygon (see geometry_type).
    One row per office; one
    per client site that deployed staff report to. Soft-retired via `active`,
    never deleted once events reference it (presence_events FK is RESTRICT)."""
    __tablename__ = "geofences"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(160), nullable=False)
    kind = Column(String(16), nullable=False)  # office | client_site
    # 6 dp ≈ 0.11 m — more is false precision.
    latitude = Column(Numeric(9, 6), nullable=False)
    longitude = Column(Numeric(9, 6), nullable=False)
    radius_m = Column(Integer, nullable=False)  # >= 100 (GF-08)
    # circle (lat/lng + radius) | polygon (a drawn area). For a polygon the
    # three columns above hold its ENCLOSING circle — what a phone's OS region
    # monitor can watch (GF-07) — and `polygon` decides inside/outside.
    geometry_type = Column(String(16), nullable=False, default="circle", server_default="circle")
    polygon = Column(JSONB, nullable=True)  # [[lng, lat], …] one outer ring, GeoJSON order, not closed
    address = Column(Text, nullable=True)
    # IANA. A crossing's DATE is local to the fence, not the server.
    timezone = Column(String(64), nullable=False, default="Asia/Kolkata", server_default="Asia/Kolkata")
    client_id = Column(String, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    active = Column(Boolean, nullable=False, default=True, server_default="true")
    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("kind IN ('office','client_site')", name="geofences_kind_check"),
        CheckConstraint("radius_m >= 100", name="geofences_radius_min"),
        CheckConstraint("geometry_type IN ('circle','polygon')", name="geofences_geometry_type_check"),
        Index("geofences_active_idx", "active"),
        Index("geofences_kind_client_idx", "kind", "client_id"),
    )


class PresenceEvent(Base):
    """One row per boundary crossing. Append-only: never updated, never
    deleted except by the 13-month retention job (GF-17)."""
    __tablename__ = "presence_events"

    # Client-generated — the idempotency key (GF-10).
    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    geofence_id = Column(String, ForeignKey("geofences.id", ondelete="RESTRICT"), nullable=False)
    event_type = Column(String(8), nullable=False)  # enter | exit
    occurred_at = Column(DateTime(timezone=True), nullable=False)  # when the phone detected it
    received_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    accuracy_m = Column(Integer, nullable=True)
    source = Column(String(16), nullable=False, default="auto", server_default="auto")
    # Android only. null on iOS means UNKNOWN, not false.
    is_mock = Column(Boolean, nullable=True)
    # Set by GF-12. The row is kept and excluded from rollups.
    discarded_reason = Column(Text, nullable=True)
    device_id = Column(String(128), nullable=True)   # install-scoped, not a hardware id
    app_version = Column(String(32), nullable=True)

    __table_args__ = (
        CheckConstraint("event_type IN ('enter','exit')", name="presence_events_type_check"),
        Index("presence_events_user_occurred_idx", "user_id", "occurred_at"),
        Index("presence_events_fence_occurred_idx", "geofence_id", "occurred_at"),
    )


class PresenceDay(Base):
    """Per-user-per-date rollup, recomputed from presence_events. Cheap to
    rebuild; never the source of truth — if the §7 rules change, drop and
    rebuild (services.presence.rebuild_presence_days)."""
    __tablename__ = "presence_days"

    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day = Column(Date, primary_key=True)  # local to the fence's timezone
    # Where the bulk of the day was spent (§8: overlapping fences → most time).
    geofence_id = Column(String, ForeignKey("geofences.id", ondelete="RESTRICT"), nullable=False)
    first_enter_at = Column(DateTime(timezone=True), nullable=True)
    last_exit_at = Column(DateTime(timezone=True), nullable=True)  # null = never saw them leave
    minutes_inside = Column(Integer, nullable=False, default=0)
    crossings = Column(Integer, nullable=False, default=0)
    confidence = Column(String(12), nullable=False)  # high | partial | unreliable
    # Why confidence is what it is — the manager must see WHY, not just THAT.
    confidence_reasons = Column(JSONB, nullable=False, default=list, server_default="[]")
    computed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint("confidence IN ('high','partial','unreliable')", name="presence_days_confidence_check"),
        Index("presence_days_day_idx", "day"),
    )
