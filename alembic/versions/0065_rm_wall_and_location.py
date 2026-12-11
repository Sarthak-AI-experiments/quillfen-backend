"""RM wall engagement (tags/acks/comments/edit) + users.location.

Turns the department wall into a threaded, taggable feed:
  - dept_posts.edited_at  : set when an author edits their post.
  - dept_post_tags        : who is tagged on a post (author tags people; tagged
                            users get notified).
  - dept_post_acks        : per-user acknowledgement of a post.
  - dept_post_comments    : threaded comments on a post.

Also adds users.location (an RM-editable field; onboarding-sourced fields stay
read-only in the RM profile) to drive location-wise headcount breakdowns.

Revision ID: 0065_rm_wall_and_location
Revises: 0064_perf_reviews
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0065_rm_wall_and_location"
down_revision: Union[str, None] = "0064_perf_reviews"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("dept_posts", sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("location", sa.String(120), nullable=True))
    op.create_index("users_location_idx", "users", ["location"])

    op.create_table(
        "dept_post_tags",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("post_id", sa.String(), sa.ForeignKey("dept_posts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("post_id", "user_id", name="dept_post_tags_post_user_uniq"),
    )
    op.create_index("dept_post_tags_post_idx", "dept_post_tags", ["post_id"])
    op.create_index("dept_post_tags_user_idx", "dept_post_tags", ["user_id"])

    op.create_table(
        "dept_post_acks",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("post_id", sa.String(), sa.ForeignKey("dept_posts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("post_id", "user_id", name="dept_post_acks_post_user_uniq"),
    )
    op.create_index("dept_post_acks_post_idx", "dept_post_acks", ["post_id"])

    op.create_table(
        "dept_post_comments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("post_id", sa.String(), sa.ForeignKey("dept_posts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("author_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("dept_post_comments_post_idx", "dept_post_comments", ["post_id", "created_at"])


def downgrade() -> None:
    op.drop_index("dept_post_comments_post_idx", table_name="dept_post_comments")
    op.drop_table("dept_post_comments")
    op.drop_index("dept_post_acks_post_idx", table_name="dept_post_acks")
    op.drop_table("dept_post_acks")
    op.drop_index("dept_post_tags_user_idx", table_name="dept_post_tags")
    op.drop_index("dept_post_tags_post_idx", table_name="dept_post_tags")
    op.drop_table("dept_post_tags")
    op.drop_index("users_location_idx", table_name="users")
    op.drop_column("users", "location")
    op.drop_column("dept_posts", "edited_at")
