"""A vendor resource actually working — one row per person per deployment.

This is the object the app has never had. Selection used to stamp `decided_at`,
fill the requirement and notify the internal team; nothing recorded that a
person is now WORKING, from when, at what rate, under which SOW, or when it
ends. Bench/Deployed reads `users.is_on_bench`, which only covers Acme's own
employees, so vendor contractors were invisible.

The product owner's rules (2026-08-29), and the reasons they shape the schema:

  ONE ROW PER PERSON PER DEPLOYMENT. Not per person: the same contractor gets
  redeployed, and each deployment has its own dates, rate and paperwork.

  A FRESH SOW EVERY TIME, never an edit. A signed SOW is a legal artefact —
  amending one would rewrite a document both parties signed. So any change in
  circumstances produces a NEW deployment, and `previous_deployment_id` links
  it to the one it follows.

  AN EXTENSION IS A NEW DEPLOYMENT. "We generally generate a new SOW so we have
  to consider it as a new deployment maybe we can link to past deployment which
  we extended." That chain is what makes total tenure, rate history at each
  renewal, and who-replaced-whom answerable.

  SOW EXPIRY IS THE DEPLOYMENT END DATE. One field, not two things to keep in
  step.

Recruitment vendors never get one of these: they place a candidate onto Acme
payroll for a one-time commission, so there is no ongoing deployment to track.
"""
import uuid

from sqlalchemy import (
    Column, Date, DateTime, Float, ForeignKey, Index, String, Text, func,
)

from app.database import Base


# pending  — selected, vendor not yet engaged
# active   — SOW signed, resource working and billable
# ended    — ran to its end date, or was replaced/superseded by an extension
DEPLOYMENT_STATUSES = ("pending", "active", "ended")

# Why this deployment exists. `new` is a first placement; the rest all follow
# a predecessor, which is what previous_deployment_id points at.
DEPLOYMENT_ORIGINS = ("new", "extension", "redeployment", "replacement")


class Deployment(Base):
    __tablename__ = "deployments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))

    vendor_company_id = Column(
        String, ForeignKey("companies.id", ondelete="CASCADE"), nullable=True   # null when on Acme payroll
    )
    # in_house = Acme payroll · vendor = a vendor's person (vendor_company_id names them)
    payroll = Column(String(16), nullable=False, default="vendor", server_default="vendor")
    candidate_id = Column(
        String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False
    )
    # The requirement this came from. Kept even after the JD is filled, because
    # it is where the role and client came from.
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True)
    # The submission that was selected — the provenance of the whole thing.
    assignment_id = Column(
        String, ForeignKey("jd_assignments.id", ondelete="SET NULL"), nullable=True
    )

    status = Column(String, nullable=False, default="pending")
    origin = Column(String, nullable=False, default="new")
    # An extension/redeployment/replacement points at what it follows. Null on
    # a first placement.
    previous_deployment_id = Column(
        String, ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True
    )

    # Commercials. The rate is per deployment, not per vendor: it is
    # renegotiated at each renewal, and the old SOW keeps whatever was agreed
    # for its own period.
    monthly_rate = Column(Float, nullable=True)
    rate_currency = Column(String, nullable=True, default="INR")
    role = Column(String, nullable=True)
    work_location = Column(String, nullable=True)

    onboarding_date = Column(Date, nullable=True)
    billing_start = Column(Date, nullable=True)
    # Also the SOW expiry — one field, per the product owner.
    billing_end = Column(Date, nullable=True)

    notes = Column(Text, nullable=True)
    # Who on the RM team runs this engagement after the recruiter hands off.
    # Assignable (one account manager owning every deployment for a client); falls back to
    # created_by for nudges when unset.
    rm_owner_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("deployments_vendor_idx", "vendor_company_id", "status"),
        Index("deployments_candidate_idx", "candidate_id"),
        Index("deployments_jd_idx", "jd_id"),
        # The nudge asks "whose deployment ends soon?" — that is this index.
        Index("deployments_billing_end_idx", "billing_end", "status"),
        Index("deployments_previous_idx", "previous_deployment_id"),
    )


CHECKIN_HEALTH = ("good", "watch", "problem")


class DeploymentCheckin(Base):
    """The RM team's periodic word on a running deployment — written BY the
    team ABOUT the engagement, never requested from the deployed person (the
    self-report design produced zero rows in its lifetime). Three healths and
    a mandatory note: the note is the record, the colour is the index."""
    __tablename__ = "deployment_checkins"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    deployment_id = Column(String, ForeignKey("deployments.id", ondelete="CASCADE"), nullable=False)
    health = Column(String, nullable=False)  # good | watch | problem
    note = Column(Text, nullable=False)
    checkin_date = Column(Date, nullable=False, server_default=func.current_date())
    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("deployment_checkins_deployment_idx", "deployment_id", "created_at"),
        Index("deployment_checkins_health_idx", "health", "created_at"),
    )
