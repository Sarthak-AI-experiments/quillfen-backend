import uuid
from sqlalchemy import Column, String, Float, Integer, Text, DateTime, ForeignKey, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class PerfReview(Base):
    """A performance review for one consultant in one cycle.

    Supports the Ops > Performance engine: weekly *pulse* and monthly *formal*
    reviews. KRAs / strengths / focus areas are stored as JSONB so the catalogue
    can evolve without migrations. One row per (user, cycle, period).
    """
    __tablename__ = "perf_reviews"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    cycle = Column(String, nullable=False)                 # e.g. "Jun 2026"
    period = Column(String, nullable=False, default="monthly")  # monthly | weekly
    score = Column(Float, nullable=False, default=0)       # 1.0 – 5.0
    goals_met = Column(Integer, nullable=False, default=0)
    goals_total = Column(Integer, nullable=False, default=0)
    note = Column(Text, nullable=True)
    kras = Column(JSONB, nullable=True)                    # [{"key": str, "value": 0-100}]
    strengths = Column(JSONB, nullable=True)               # [str]
    focus_areas = Column(JSONB, nullable=True)             # [str]
    reviewer_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "cycle", "period", name="perf_reviews_user_cycle_period_uq"),
        Index("perf_reviews_user_idx", "user_id", "period"),
    )
