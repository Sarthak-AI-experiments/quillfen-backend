"""The Resources roster — bench people managed toward client deployments.

Replaces Notion + Google Sheets (Bench-to-Billing step 3). A resource IS a
Candidate (market profiles included — Q1); this table only adds the managed
lifecycle: the two HUMAN-set states (training | bench — entry to bench is
gated by a passing mock), while Client-Interview and Deployed are DERIVED
live from submissions and deployments, never stored. Exclusion (failed
quality bar) is an archive with a reason — reversible, never a delete.
"""
import uuid

from sqlalchemy import Column, String, Text, DateTime, Date, ForeignKey, Index
from sqlalchemy.sql import func

from app.database import Base

RESOURCE_STATES = ("training", "bench")


class Resource(Base):
    __tablename__ = "resources"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False, unique=True)
    state = Column(String, nullable=False, default="training")  # training | bench
    state_since = Column(Date, nullable=False, server_default=func.current_date())
    excluded_at = Column(DateTime(timezone=True), nullable=True)
    excluded_reason = Column(Text, nullable=True)
    added_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class ResourceEvent(Base):
    """Append-only lifecycle trail: added, state moves, exclusions, restores."""
    __tablename__ = "resource_events"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    resource_id = Column(String, ForeignKey("resources.id", ondelete="CASCADE"), nullable=False)
    event = Column(String, nullable=False)   # added | to_training | to_bench | excluded | restored
    reason = Column(Text, nullable=True)
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (Index("resource_events_resource_idx", "resource_id"),)
