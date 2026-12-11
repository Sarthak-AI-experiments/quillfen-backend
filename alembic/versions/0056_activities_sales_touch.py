"""Extend `activities` with sales-touch fields.

Per discovery decision (Q3) the sales Activity entity reuses the existing
generic `activities` audit-log table. All new columns are NULLABLE so existing
audit writes (entity_type/entity_id/action/actor_id/payload) keep working
untouched; a row is a "sales touch" when `touch_type` is set.

Columns added (all nullable):
  - touch_type       : email_out | email_in | call | linkedin_touch | meeting | note
  - direction        : outbound | inbound
  - outcome          : connected | voicemail | no_answer | replied | bounced
  - contact_id       : FK -> company_contacts.id (the person contacted)
  - template_id      : FK -> cadences.id (template/sequence used), SET NULL
  - occurred_at      : when the touch happened (distinct from created_at logging time)
  - next_action_date : the single future next action for the linked lead/opportunity

Polymorphic linkage reuses the existing entity_type/entity_id columns
('lead' | 'opportunity' | 'company' | ...).

Revision ID: 0056_activities_sales_touch
Revises: 0055_conversions_to_opportunity
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0056_activities_sales_touch"
down_revision: Union[str, None] = "0055_conversions_to_opportunity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


TOUCH_TYPES = ("email_out", "email_in", "call", "linkedin_touch", "meeting", "note")
DIRECTIONS = ("outbound", "inbound")
OUTCOMES = ("connected", "voicemail", "no_answer", "replied", "bounced")


def upgrade() -> None:
    op.add_column("activities", sa.Column("touch_type", sa.String(), nullable=True))
    op.add_column("activities", sa.Column("direction", sa.String(), nullable=True))
    op.add_column("activities", sa.Column("outcome", sa.String(), nullable=True))
    op.add_column("activities", sa.Column("contact_id", sa.String(), nullable=True))
    op.add_column("activities", sa.Column("template_id", sa.String(), nullable=True))
    op.add_column("activities", sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("activities", sa.Column("next_action_date", sa.Date(), nullable=True))

    op.create_foreign_key(
        "activities_contact_id_fkey", "activities", "company_contacts",
        ["contact_id"], ["id"], ondelete="SET NULL",
    )
    op.create_foreign_key(
        "activities_template_id_fkey", "activities", "cadences",
        ["template_id"], ["id"], ondelete="SET NULL",
    )

    op.create_check_constraint(
        "activities_touch_type_check", "activities",
        "touch_type IS NULL OR touch_type IN (%s)" % ", ".join("'%s'" % t for t in TOUCH_TYPES),
    )
    op.create_check_constraint(
        "activities_direction_check", "activities",
        "direction IS NULL OR direction IN (%s)" % ", ".join("'%s'" % d for d in DIRECTIONS),
    )
    op.create_check_constraint(
        "activities_outcome_check", "activities",
        "outcome IS NULL OR outcome IN (%s)" % ", ".join("'%s'" % o for o in OUTCOMES),
    )

    # Touch timeline per entity, and the next-action queue.
    op.create_index(
        "activities_touch_entity_idx", "activities",
        ["entity_type", "entity_id", "occurred_at"],
        postgresql_where=sa.text("touch_type IS NOT NULL"),
    )
    op.create_index(
        "activities_next_action_idx", "activities", ["next_action_date"],
        postgresql_where=sa.text("next_action_date IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("activities_next_action_idx", table_name="activities")
    op.drop_index("activities_touch_entity_idx", table_name="activities")

    op.drop_constraint("activities_outcome_check", "activities", type_="check")
    op.drop_constraint("activities_direction_check", "activities", type_="check")
    op.drop_constraint("activities_touch_type_check", "activities", type_="check")

    op.drop_constraint("activities_template_id_fkey", "activities", type_="foreignkey")
    op.drop_constraint("activities_contact_id_fkey", "activities", type_="foreignkey")

    op.drop_column("activities", "next_action_date")
    op.drop_column("activities", "occurred_at")
    op.drop_column("activities", "template_id")
    op.drop_column("activities", "contact_id")
    op.drop_column("activities", "outcome")
    op.drop_column("activities", "direction")
    op.drop_column("activities", "touch_type")
