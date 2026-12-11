from pydantic import BaseModel, EmailStr, Field


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class GoogleLoginRequest(BaseModel):
    # The Google ID token (a JWT) returned by Google Identity Services on the client.
    credential: str


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=200)


class MeResponse(BaseModel):
    id: str
    email: str
    name: str
    profile_id: str | None = None
    profile_name: str | None = None
    is_admin: bool = False
    is_candidate: bool = False
    active: bool
    theme_pref: str = "auto"
    phone: str | None = None
    designation: str | None = None
    linkedin_url: str | None = None


class SignatureRequest(BaseModel):
    phone: str | None = Field(default=None, max_length=20)
    linkedin_url: str | None = Field(default=None, max_length=300)


class ThemePrefRequest(BaseModel):
    theme_pref: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetTokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=2000)


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=1, max_length=2000)
    new_password: str = Field(min_length=8, max_length=200)
