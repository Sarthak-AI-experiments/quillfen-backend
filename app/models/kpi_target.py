import uuid
from sqlalchemy import Column, String, Numeric, DateTime, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base


class KpiTarget(Base):
    """Admin-configurable benchmark numbers for the dashboards (M7). Keyed by
    (role_view, metric). Seeded with the spec defaults in migration 0058.
    """
    __tablename__ = "kpi_targets"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    role_view = Column(String, nullable=False)  # LEAD_GEN | BDM | BD_HEAD
    metric = Column(String, nullable=False)
    target_low = Column(Numeric(18, 2), nullable=True)
    target_high = Column(Numeric(18, 2), nullable=True)
    unit = Column(String, nullable=False, default="count", server_default="count")    # count|percent
    period = Column(String, nullable=False, default="week", server_default="week")    # day|week|month
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("role_view", "metric", name="kpi_targets_role_metric_uniq"),
    )
