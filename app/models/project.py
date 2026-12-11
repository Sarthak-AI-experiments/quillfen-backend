"""Project + project membership.

Projects are intentionally light: a name, optional client link, billability,
and a member list. Used for timesheet logging and capacity reporting.
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, Date, ForeignKey, Index, Boolean, Float
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Project(Base):
    __tablename__ = "projects"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code = Column(String, nullable=False, unique=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    client_company_id = Column(String, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    # L2 reviewer for timesheets on this project. Optional — when unset, only
    # the line manager (user.manager_id / secondary_manager_id) gets the
    # feedback-request email on submit.
    resource_manager_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status = Column(String, nullable=False, default="active")  # active | on_hold | completed | archived
    start_date = Column(Date, nullable=True)
    end_date = Column(Date, nullable=True)
    billable = Column(Boolean, nullable=False, default=True)
    default_hourly_rate = Column(Float, nullable=True)
    color = Column(String, nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("projects_code_idx", "code"),
        Index("projects_status_idx", "status"),
        Index("projects_client_idx", "client_company_id"),
        Index("projects_resource_manager_idx", "resource_manager_id"),
        Index("projects_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class ProjectMember(Base):
    __tablename__ = "project_members"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role = Column(String, nullable=False, default="member")  # member | lead
    allocation_pct = Column(Float, nullable=True)  # 0–100
    assigned_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    assigned_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    __table_args__ = (
        Index("project_members_proj_user_uniq", "project_id", "user_id", unique=True),
        Index("project_members_user_idx", "user_id"),
    )
