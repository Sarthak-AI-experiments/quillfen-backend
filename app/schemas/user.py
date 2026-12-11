from pydantic import BaseModel, EmailStr, Field
from typing import Optional, Literal
from datetime import datetime, date


Gender = Literal["male", "female", "other"]


class UserCreate(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=100)
    # Password is optional when `send_invite` is true (default): the API
    # generates a random temp password and the user sets their own via the
    # invite link. If you pass a password explicitly, it's used as-is.
    password: Optional[str] = Field(default=None, min_length=8, max_length=200)
    send_invite: bool = True
    profile_id: Optional[str] = None  # required unless candidate-onboarding flow assigns later
    manager_id: Optional[str] = None
    secondary_manager_id: Optional[str] = None
    gender: Optional[Gender] = None
    hire_date: Optional[date] = None
    exit_date: Optional[date] = None
    probation_days: Optional[int] = Field(default=None, ge=0, le=365)


class UserInviteVerifyOut(BaseModel):
    email: str
    name: str
    expires_at: datetime


class UserInviteAccept(BaseModel):
    token: str
    new_password: str = Field(min_length=8, max_length=200)


class UserUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    attendance_tracked: Optional[bool] = None
    profile_id: Optional[str] = None  # empty string clears, real id assigns
    active: Optional[bool] = None
    manager_id: Optional[str] = None  # use empty string "" to clear
    secondary_manager_id: Optional[str] = None  # use empty string "" to clear
    gender: Optional[Gender] = None
    hire_date: Optional[date] = None
    exit_date: Optional[date] = None
    probation_days: Optional[int] = Field(default=None, ge=0, le=365)


class UserResetPassword(BaseModel):
    new_password: str = Field(min_length=8, max_length=200)


class UserOut(BaseModel):
    id: str
    email: str
    name: str
    attendance_tracked: bool = True
    active: bool
    manager_id: Optional[str] = None
    secondary_manager_id: Optional[str] = None
    gender: Optional[str] = None
    hire_date: Optional[date] = None
    exit_date: Optional[date] = None
    probation_days: Optional[int] = None
    profile_id: Optional[str] = None
    profile_name: Optional[str] = None
    created_at: datetime
