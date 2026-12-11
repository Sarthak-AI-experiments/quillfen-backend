"""A one-time commission owed to a recruitment vendor.

The other half of the vendor split. A staffing vendor supplies a contractor and
is billed monthly under a SOW — that is a Deployment. A recruitment vendor
places someone onto Acme's own payroll and is paid ONCE — that is this.

Deliberately not squeezed into Deployment: a deployment is built around
duration (rate, billing window, extensions, an expiring SOW), and a commission
has none of those. Half the columns would be permanently null and the expiry
nudge would have to learn to skip them.

The amount is resolved at placement rather than read live from the vendor, so
a later change to their standard rate never rewrites what was owed on a hire
that already happened.
"""
import uuid

from sqlalchemy import (
    Column, Date, DateTime, Float, ForeignKey, Index, String, Text, func,
)

from app.database import Base


# due      — placement made, nothing raised yet
# invoiced — the vendor has billed us
# paid     — settled
# waived   — agreed not payable (a dispute, or a hire that fell through)
COMMISSION_STATUSES = ("due", "invoiced", "paid", "waived")


class PlacementCommission(Base):
    __tablename__ = "placement_commissions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))

    vendor_company_id = Column(
        String, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    candidate_id = Column(
        String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False
    )
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True)
    assignment_id = Column(
        String, ForeignKey("jd_assignments.id", ondelete="SET NULL"), nullable=True
    )

    status = Column(String, nullable=False, default="due")

    # Snapshotted from the vendor at placement time. Changing their standard
    # commission later must not rewrite what was owed on an earlier hire.
    rate_value = Column(Float, nullable=True)
    rate_unit = Column(String, nullable=True)      # 'percent' | 'amount'
    # The percentage's base, when the unit is percent. Null until someone knows
    # the salary — the app does not hold candidate CTC.
    annual_ctc = Column(Float, nullable=True)
    # What is actually owed. Computed from the above when it can be, typed in
    # when it cannot.
    amount = Column(Float, nullable=True)
    currency = Column(String, nullable=True, default="INR")

    invoice_ref = Column(String, nullable=True)
    invoiced_on = Column(Date, nullable=True)
    paid_on = Column(Date, nullable=True)
    # When payment is expected — invoiced_on plus the vendor's payment terms.
    due_on = Column(Date, nullable=True)

    notes = Column(Text, nullable=True)
    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("placement_commissions_vendor_idx", "vendor_company_id", "status"),
        Index("placement_commissions_candidate_idx", "candidate_id"),
        # "What is overdue?" is the question this table exists to answer.
        Index("placement_commissions_due_idx", "due_on", "status"),
    )
