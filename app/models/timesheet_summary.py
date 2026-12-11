"""AI summary of one person's timesheets for a whole month.

Stored so opening the month doesn't call the model again. `source_fingerprint`
is a hash of every entry the summary was written from; when any entry in the
month changes the fingerprint no longer matches and the summary reads as out of
date until someone regenerates it. One row per (user, month) — regenerating
overwrites. A summary written mid-month covers the days up to `covers_until`.
"""
import uuid

from sqlalchemy import Column, Date, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class TimesheetMonthSummary(Base):
    __tablename__ = "timesheet_month_summaries"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    month = Column(Date, nullable=False)            # first day of the month
    summary = Column(Text, nullable=False)
    points = Column(JSONB, nullable=False, default=list, server_default="[]")  # the month's distinct workstreams
    source_fingerprint = Column(String(40), nullable=False)
    days_covered = Column(Integer, nullable=False, default=0)    # days with a written entry
    entry_count = Column(Integer, nullable=False, default=0)
    covers_until = Column(Date, nullable=True)                   # last entry date included
    provider = Column(String, nullable=True)   # bedrock | gemini | dev_stub
    model = Column(String, nullable=True)
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)
    generated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    generated_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("timesheet_month_summaries_user_month_uniq", "user_id", "month", unique=True),
        Index("timesheet_month_summaries_actor_idx", "generated_by_id", "generated_at"),
    )
