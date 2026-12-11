"""phase 3: tasks + activities

Revision ID: 0003_phase3
Revises: 0002_phase2
Create Date: 2026-04-30
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0003_phase3"
down_revision: Union[str, None] = "0002_phase2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("entity_type", sa.String(), nullable=True),
        sa.Column("entity_id", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="todo"),
        sa.Column("priority", sa.String(), nullable=False, server_default="normal"),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assignee_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("originator_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("tasks_entity_idx", "tasks", ["entity_type", "entity_id"])
    op.create_index("tasks_assignee_idx", "tasks", ["assignee_id"])
    op.create_index("tasks_status_idx", "tasks", ["status"])
    op.create_index("tasks_due_at_idx", "tasks", ["due_at"])
    op.create_index("tasks_priority_idx", "tasks", ["priority"])
    op.create_index("tasks_custom_fields_gin_idx", "tasks", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "activities",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("entity_type", sa.String(), nullable=False),
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("activities_entity_idx", "activities", ["entity_type", "entity_id", "created_at"])
    op.create_index("activities_actor_idx", "activities", ["actor_id", "created_at"])


def downgrade() -> None:
    op.drop_index("activities_actor_idx", table_name="activities")
    op.drop_index("activities_entity_idx", table_name="activities")
    op.drop_table("activities")

    for ix in (
        "tasks_custom_fields_gin_idx", "tasks_priority_idx", "tasks_due_at_idx",
        "tasks_status_idx", "tasks_assignee_idx", "tasks_entity_idx",
    ):
        op.drop_index(ix, table_name="tasks")
    op.drop_table("tasks")
