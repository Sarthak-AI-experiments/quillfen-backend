"""Lead state machine: replace leads.status with the 12-state `state` column.

Part of the structured sales-cycle feature set (Phase 1). The legacy lead
`status` (new|contacted|qualified|disqualified|converted) is replaced by the
state-machine column `state` whose permitted values are the 12 sales states
enforced server-side by app.services.state_machine.

Columns added to `leads`:
  - state            : NEW | QUALIFIED | CONTACTED | IN_FOLLOW_UP | ENGAGED
                       | MEETING_SCHEDULED | PROPOSAL_SENT | NEGOTIATION
                       | PARKED | CLOSED_WON | CLOSED_LOST | DISQUALIFIED
                       (only NEW..DISQUALIFIED, MEETING_SCHEDULED are reachable
                        for a Lead; the deal-only states live on opportunities.)
  - contact_id       : FK -> company_contacts.id (the sales contact this lead is for)
  - demand_signal    : free text, e.g. "hiring post for 4 data engineers"
  - qual_need / qual_authority / qual_uses_contract_staffing : qualification booleans
  - lead_score       : computed integer (seniority + segment + demand_signal)
  - parked_until     : date a PARKED lead re-surfaces
  - disqualify_reason: reason captured on NEW/ENGAGED -> DISQUALIFIED

status -> state value migration:
  new -> NEW, contacted -> CONTACTED, qualified -> QUALIFIED,
  disqualified -> DISQUALIFIED, converted -> MEETING_SCHEDULED
(converted maps to MEETING_SCHEDULED because that is the lead state from which
 a lead converts into an opportunity; the opportunity carries the deal forward.)

Revision ID: 0053_lead_state_machine
Revises: 0053_comment_kind
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0053_lead_state_machine"
down_revision: Union[str, None] = "0053_comment_kind"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


LEAD_STATES = (
    "NEW", "QUALIFIED", "CONTACTED", "IN_FOLLOW_UP", "ENGAGED",
    "MEETING_SCHEDULED", "PROPOSAL_SENT", "NEGOTIATION", "PARKED",
    "CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED",
)

STATUS_TO_STATE = {
    "new": "NEW",
    "contacted": "CONTACTED",
    "qualified": "QUALIFIED",
    "disqualified": "DISQUALIFIED",
    "converted": "MEETING_SCHEDULED",
}

# reverse map for downgrade; states with no legacy equivalent collapse to 'contacted'
STATE_TO_STATUS = {
    "NEW": "new",
    "QUALIFIED": "qualified",
    "CONTACTED": "contacted",
    "DISQUALIFIED": "disqualified",
    "MEETING_SCHEDULED": "converted",
}


def upgrade() -> None:
    # --- new columns (state nullable first, backfill, then NOT NULL) ---
    op.add_column("leads", sa.Column("state", sa.String(), nullable=True))
    op.add_column("leads", sa.Column("contact_id", sa.String(), nullable=True))
    op.add_column("leads", sa.Column("demand_signal", sa.Text(), nullable=True))
    op.add_column("leads", sa.Column("qual_need", sa.Boolean(), nullable=True))
    op.add_column("leads", sa.Column("qual_authority", sa.Boolean(), nullable=True))
    op.add_column("leads", sa.Column("qual_uses_contract_staffing", sa.Boolean(), nullable=True))
    op.add_column("leads", sa.Column("lead_score", sa.Integer(), nullable=True))
    op.add_column("leads", sa.Column("parked_until", sa.Date(), nullable=True))
    op.add_column("leads", sa.Column("disqualify_reason", sa.String(), nullable=True))

    op.create_foreign_key(
        "leads_contact_id_fkey", "leads", "company_contacts",
        ["contact_id"], ["id"], ondelete="SET NULL",
    )

    # --- backfill state from legacy status ---
    for status, state in STATUS_TO_STATE.items():
        op.execute(
            sa.text("UPDATE leads SET state = :state WHERE status = :status")
            .bindparams(state=state, status=status)
        )
    # any unexpected legacy status -> NEW (safety net)
    op.execute("UPDATE leads SET state = 'NEW' WHERE state IS NULL")

    op.alter_column("leads", "state", nullable=False, server_default="NEW")

    # CHECK constraint enforces the enum at the DB layer (matches repo convention).
    op.create_check_constraint(
        "leads_state_check", "leads",
        "state IN (%s)" % ", ".join("'%s'" % s for s in LEAD_STATES),
    )

    # --- swap indexes: drop status index, add state/parked indexes ---
    op.drop_index("leads_status_idx", table_name="leads")
    op.drop_column("leads", "status")

    op.create_index("leads_state_idx", "leads", ["state"])
    op.create_index("leads_parked_until_idx", "leads", ["parked_until"])
    op.create_index("leads_contact_id_idx", "leads", ["contact_id"])
    # Composite index for the "My Day" / outreach queue: owner + next-up ordering.
    op.create_index("leads_owner_state_idx", "leads", ["owner_id", "state"])


def downgrade() -> None:
    op.drop_index("leads_owner_state_idx", table_name="leads")
    op.drop_index("leads_contact_id_idx", table_name="leads")
    op.drop_index("leads_parked_until_idx", table_name="leads")
    op.drop_index("leads_state_idx", table_name="leads")

    # restore legacy status column
    op.add_column("leads", sa.Column("status", sa.String(), nullable=True))
    for state, status in STATE_TO_STATUS.items():
        op.execute(
            sa.text("UPDATE leads SET status = :status WHERE state = :state")
            .bindparams(status=status, state=state)
        )
    # deal-only / intermediate states with no legacy equivalent -> 'contacted'
    op.execute("UPDATE leads SET status = 'contacted' WHERE status IS NULL")
    op.alter_column("leads", "status", nullable=False, server_default="new")
    op.create_index("leads_status_idx", "leads", ["status"])

    op.drop_constraint("leads_state_check", "leads", type_="check")
    op.drop_constraint("leads_contact_id_fkey", "leads", type_="foreignkey")

    op.drop_column("leads", "disqualify_reason")
    op.drop_column("leads", "parked_until")
    op.drop_column("leads", "lead_score")
    op.drop_column("leads", "qual_uses_contract_staffing")
    op.drop_column("leads", "qual_authority")
    op.drop_column("leads", "qual_need")
    op.drop_column("leads", "demand_signal")
    op.drop_column("leads", "contact_id")
    op.drop_column("leads", "state")
