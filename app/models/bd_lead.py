"""The living sheet — BD lead rows.

Deliberately shaped like the team's Excel tracker, not like a CRM: every
column nullable, no lifecycle state, no required workflow. The four channel
columns hold the sheet's own vocabulary (Not Started / Attempted / Connected /
No Response / Rejected). Power lives around the row, not in the schema.

BdLeadEvent is the invisible history: every cell edit appends one row, so the
remark trail, a future timeline, and reporting are all derivable without ever
asking a BD to "log an activity".
"""
import uuid

from sqlalchemy import UniqueConstraint, Column, Date, DateTime, ForeignKey, Index, String, Text, func

from app.database import Base

CHANNEL_STATUSES = ("Not Started", "Attempted", "Connected", "No Response", "Rejected")
CHANNELS = ("call_status", "email_status", "linkedin_status", "whatsapp_status")
HIGHLIGHTS = ("yellow", "green", "blue", "pink")


class BdLead(Base):
    __tablename__ = "bd_leads"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    added_on = Column(Date, nullable=True)

    name = Column(String, nullable=True)
    designation = Column(String, nullable=True)
    company = Column(String, nullable=True)
    location = Column(String, nullable=True)
    phone = Column(String, nullable=True)
    email = Column(String, nullable=True)
    linkedin_url = Column(String, nullable=True)

    call_status = Column(String, nullable=True)
    email_status = Column(String, nullable=True)
    linkedin_status = Column(String, nullable=True)
    whatsapp_status = Column(String, nullable=True)

    # What they typed ("in 2 days", "TBD") and what it parsed to. The raw text
    # is what renders — the parsed date is what sorts and alarms.
    follow_up_raw = Column(String, nullable=True)
    follow_up_on = Column(Date, nullable=True)

    # Where the lead came from (LinkedIn / referral / event / list…) — the
    # column that later says which channel actually produces clients.
    source = Column(String, nullable=True)

    remarks = Column(Text, nullable=True)
    # Excel's highlighter: a private marker, meaning owned by its author.
    highlight = Column(String, nullable=True)
    # Set when this lead became a client — the row stays (the sheet is the
    # history), linking to the company it turned into.
    converted_company_id = Column(String, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)

    notes = Column(Text, nullable=True)                     # the drawer's Notes page; not event-logged
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("bd_leads_owner_idx", "owner_id"),
        Index("bd_leads_follow_up_idx", "follow_up_on"),
        Index("bd_leads_email_idx", "email"),
    )


class BdLeadEvent(Base):
    __tablename__ = "bd_lead_events"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lead_id = Column(String, ForeignKey("bd_leads.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    field = Column(String, nullable=False)
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("bd_lead_events_lead_idx", "lead_id", "created_at"),
    )


class BdOutreachSend(Base):
    """One row per outreach email queued from the sheet — the guardrail ledger.

    The daily cap (per BD) and the don't-resend-the-same-template-within-14-days
    rule both count against this table, and it doubles as 'what has this lead
    already received'.
    """
    __tablename__ = "bd_outreach_sends"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lead_id = Column(String, ForeignKey("bd_leads.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    template_family_id = Column(String, nullable=True)
    subject = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("bd_outreach_lead_idx", "lead_id", "created_at"),
        Index("bd_outreach_user_idx", "user_id", "created_at"),
    )


class BdTeamMember(Base):
    """Who gets a tab on the living sheet — an explicit list managed on the
    Lead Team page. Seeded once from the Business Development department, then
    owned by admins: explicit beats derived the moment someone's department is
    mislabeled (production proved it). Lead owners always show regardless."""
    __tablename__ = "bd_team_members"

    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    added_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BdLeadShare(Base):
    """A colleague working the same lead. Ownership stays put; the share grants
    view + edit and a place on their sheet."""
    __tablename__ = "bd_lead_shares"
    __table_args__ = (
        UniqueConstraint("lead_id", "user_id", name="bd_lead_shares_lead_user_uniq"),
        Index("bd_lead_shares_user_idx", "user_id"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lead_id = Column(String, ForeignKey("bd_leads.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    shared_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BdSetting(Base):
    """Module settings, one JSON value per key — highlight colours today,
    whatever the sheet needs org-wide tomorrow."""
    __tablename__ = "bd_settings"

    key = Column(String, primary_key=True)
    value = Column(Text, nullable=False)   # JSON
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
