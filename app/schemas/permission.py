from typing import Optional
from pydantic import BaseModel, Field


class PermissionEntry(BaseModel):
    module: str
    action: str
    scope: str  # none | own | team | all


class ProfileOut(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    is_system: bool
    permissions: list[PermissionEntry]
    members: int = 0
    member_names: list[str] = []

    class Config:
        from_attributes = True


class ProfileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: Optional[str] = None
    permissions: list[PermissionEntry] = []


class ProfileUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    description: Optional[str] = None
    permissions: Optional[list[PermissionEntry]] = None


class PermissionSetOut(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    permissions: list[PermissionEntry]
    members: int = 0
    member_names: list[str] = []

    class Config:
        from_attributes = True


class PermissionSetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: Optional[str] = None
    permissions: list[PermissionEntry] = []


class PermissionSetUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    description: Optional[str] = None
    permissions: Optional[list[PermissionEntry]] = None


class MePermissionsOut(BaseModel):
    is_admin: bool
    profile: Optional[ProfileOut] = None
    permission_sets: list[PermissionSetOut] = []
    # Effective resolved matrix: module -> action -> scope
    effective: dict[str, dict[str, str]]
    # Modules gated by a config allowlist that this user is outside of; the
    # FE must not treat is_admin as a bypass for these.
    locked_modules: list[str] = []


class AssignPermissionSetsRequest(BaseModel):
    set_ids: list[str]


class AssignProfileRequest(BaseModel):
    profile_id: Optional[str] = None  # null clears
