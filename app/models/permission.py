import uuid
from sqlalchemy import Column, String, Boolean, DateTime, ForeignKey, Index, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base


class Profile(Base):
    """Named bundle of permissions ("Sales Rep", "Recruiter"). Users have one profile."""
    __tablename__ = "profiles"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False, unique=True)
    description = Column(String, nullable=True)
    is_system = Column(Boolean, nullable=False, default=False)  # seeded admin/manager/member/candidate; cannot be deleted
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("profiles_name_idx", "name"),
    )


class ProfilePermission(Base):
    """One row per (profile, module, action). Scope determines record visibility."""
    __tablename__ = "profile_permissions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    profile_id = Column(String, ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False)
    module = Column(String, nullable=False)   # e.g. "tasks", "jds", "candidates"
    action = Column(String, nullable=False)   # view | create | edit | delete | export
    scope = Column(String, nullable=False, default="none")  # none | own | team | all

    __table_args__ = (
        UniqueConstraint("profile_id", "module", "action", name="uq_profile_module_action"),
        Index("profile_permissions_profile_idx", "profile_id"),
    )


class PermissionSet(Base):
    """Additive overlay applied on top of a profile. A user can have many."""
    __tablename__ = "permission_sets"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False, unique=True)
    description = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class PermissionSetPermission(Base):
    __tablename__ = "permission_set_permissions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    set_id = Column(String, ForeignKey("permission_sets.id", ondelete="CASCADE"), nullable=False)
    module = Column(String, nullable=False)
    action = Column(String, nullable=False)
    scope = Column(String, nullable=False, default="none")

    __table_args__ = (
        UniqueConstraint("set_id", "module", "action", name="uq_set_module_action"),
        Index("permission_set_permissions_set_idx", "set_id"),
    )


class UserPermissionSet(Base):
    __tablename__ = "user_permission_sets"

    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    set_id = Column(String, ForeignKey("permission_sets.id", ondelete="CASCADE"), primary_key=True)
    assigned_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
