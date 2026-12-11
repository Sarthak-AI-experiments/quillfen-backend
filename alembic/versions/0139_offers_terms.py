"""Offers: work locations, fixed-term terms, GSTIN, clawback default 18.

- legal_entities.work_locations — the places a candidate can be posted
  (office / client / remote), printed in the letter body instead of a
  statutory address. The GST principal-place address is NOT a work
  location and is no longer printed on the letter.
- offers.work_location — the one chosen for this offer.
- Acme Solutions: GSTIN from the REG-06 certificate (2026-07-09); the
  Pune office line is a placeholder until the working address is
  confirmed.
- default clawback 18 months; a Contract Completion Bonus variable
  component for fixed-term hires.
"""
import json
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0139_offers_terms"
down_revision = "0138_offers"
branch_labels = None
depends_on = None

PUNE_OFFICE = "Office address line 1, City, State - 000000"


def upgrade():
    op.add_column("legal_entities", sa.Column("work_locations", postgresql.JSONB(), nullable=False, server_default="[]"))
    op.add_column("offers", sa.Column("work_location", postgresql.JSONB(), nullable=True))
    op.alter_column("legal_entities", "default_clawback_months", server_default="18")
    conn = op.get_bind()
    conn.execute(sa.text("update legal_entities set default_clawback_months = 18 where default_clawback_months = 12"))
    conn.execute(sa.text("""
        update legal_entities set gstin = '27AAAAA0000A1ZA', office_label = 'Pune Office', office_address = :addr,
               work_locations = cast(:locs as jsonb)
        where code = 'ENT2'"""),
        {"addr": PUNE_OFFICE, "locs": json.dumps([{"label": "Main office", "address": PUNE_OFFICE, "kind": "office"}])})
    conn.execute(sa.text("""
        update legal_entities set work_locations = cast(:locs as jsonb) where code = 'ENT1'"""),
        {"locs": json.dumps([{"label": "Noida office", "address": "Corporate office address, City, State - 000000", "kind": "office"}])})
    exists = conn.execute(sa.text("select 1 from salary_components where code = 'contract_completion_bonus'")).scalar()
    if not exists:
        conn.execute(sa.text("""
            insert into salary_components (id, code, name, kind, calc, value, part_of_ctc, variable, show_when_zero, description, active, sort, created_at, updated_at)
            values (:id, 'contract_completion_bonus', 'Contract Completion Bonus', 'earning', 'fixed_annual', 0, true, true, false,
                    'Paid on successful completion of a fixed-term contract; forfeited on early exit', true, 85, now(), now())"""),
            {"id": str(uuid.uuid4())})


def downgrade():
    op.drop_column("offers", "work_location")
    op.drop_column("legal_entities", "work_locations")
    op.alter_column("legal_entities", "default_clawback_months", server_default="12")
