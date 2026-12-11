"""Predefined organisation lists — departments and designations.

Free-text department/designation is how 'Data Engg.' and 'Data Engineering'
become two departments (Satish, 2026-08-31). Users point at these by id; the
legacy text columns on users are kept as write-through display values so
existing readers (Remind-all grouping, review filters) work unchanged.

Departments are also a permission boundary (scope 'department') and can carry
a head for approval routing. Designations are a rank, never a scope — each
maps to a DEFAULT profile that onboarding pre-selects and never forces.
"""
import uuid

from sqlalchemy import Boolean, Column, ForeignKey, Integer, String
from sqlalchemy.sql import func
from sqlalchemy import DateTime

from app.database import Base


class Department(Base):
    __tablename__ = "departments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(80), nullable=False, unique=True)
    head_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    sort = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Designation(Base):
    __tablename__ = "designations"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(120), nullable=False, unique=True)
    default_profile_id = Column(String, ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    sort = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
