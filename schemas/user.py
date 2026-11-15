import re
from datetime import datetime
from typing import Annotated, Optional

import pydantic
from pydantic import AfterValidator, EmailStr, Field, field_validator

from core.config import settings
from core.security import BCRYPT_MAX_PASSWORD_BYTES

# Emails are compared case-insensitively everywhere, so normalise at the edge.
NormalizedEmail = Annotated[EmailStr, AfterValidator(lambda v: v.strip().lower())]

Name = Annotated[str, Field(max_length=100)]


# ── Password strength validator (reusable) ────────────────────────────────────

def _validate_password_strength(password: str) -> str:
    """Enforce minimum length, at least one letter and one digit."""
    if len(password) < settings.PASSWORD_MIN_LENGTH:
        raise ValueError(f"Password must be at least {settings.PASSWORD_MIN_LENGTH} characters")
    if len(password.encode("utf-8")) > BCRYPT_MAX_PASSWORD_BYTES:
        raise ValueError(f"Password must be at most {BCRYPT_MAX_PASSWORD_BYTES} bytes long")
    if not re.search(r"[A-Za-z]", password):
        raise ValueError("Password must contain at least one letter")
    if not re.search(r"\d", password):
        raise ValueError("Password must contain at least one digit")
    return password


class _NewPasswordMixin(pydantic.BaseModel):
    new_password: str
    confirm_password: str

    @field_validator("new_password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        return _validate_password_strength(v)

    @field_validator("confirm_password")
    @classmethod
    def passwords_match(cls, v: str, info: pydantic.ValidationInfo) -> str:
        if "new_password" in info.data and v != info.data["new_password"]:
            raise ValueError("Passwords do not match")
        return v


# ── Registration ─────────────────────────────────────────────────────────────

class UserRegisterRequest(pydantic.BaseModel):
    username: Optional[str] = Field(None, max_length=255)  # accepted for compatibility; unused
    email: NormalizedEmail
    password: str
    confirm_password: str
    first_name: Name
    last_name: Name = ""

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        return _validate_password_strength(v)

    @field_validator("confirm_password")
    @classmethod
    def passwords_match(cls, v: str, info: pydantic.ValidationInfo) -> str:
        if "password" in info.data and v != info.data["password"]:
            raise ValueError("Passwords do not match")
        return v


# ── Login ─────────────────────────────────────────────────────────────────────

class DeviceInfoSchema(pydantic.BaseModel):
    device_name: str = Field(..., max_length=255)
    platform: str = Field(..., max_length=50)
    version: Optional[str] = Field(None, max_length=50)


class UserLoginRequest(pydantic.BaseModel):
    email: NormalizedEmail
    password: str = Field(..., max_length=1024)
    device_info: Optional[DeviceInfoSchema] = None


# ── Token refresh ─────────────────────────────────────────────────────────────

class TokenRefreshRequest(pydantic.BaseModel):
    refresh_token: str


class TokenRefreshResponse(pydantic.BaseModel):
    access_token: str
    # Refresh tokens are rotated on every use — the client must store this one.
    refresh_token: str
    expires_in: int   # seconds


# ── Email verification ────────────────────────────────────────────────────────

class VerifyEmailRequest(pydantic.BaseModel):
    email: NormalizedEmail
    code: str = Field(..., max_length=64)


class ResendVerificationRequest(pydantic.BaseModel):
    email: NormalizedEmail


# ── Password reset ────────────────────────────────────────────────────────────

class PasswordResetRequestSchema(pydantic.BaseModel):
    email: NormalizedEmail


class PasswordResetConfirmSchema(_NewPasswordMixin):
    token: str = Field(..., max_length=255)


# ── Change password (authenticated) ──────────────────────────────────────────

class ChangePasswordRequest(_NewPasswordMixin):
    current_password: str = Field(..., max_length=1024)


# ── Profile update ────────────────────────────────────────────────────────────

class UserProfileUpdateRequest(pydantic.BaseModel):
    first_name: Optional[Name] = None
    last_name: Optional[Name] = None


# ── Responses ─────────────────────────────────────────────────────────────────

class UserResponse(pydantic.BaseModel):
    id: str
    username: str
    email: str
    first_name: str = ""
    last_name: str = ""
    # Tokens are null when the account still has to verify its email:
    # no session exists until then.
    token: Optional[str] = None
    refresh_token: Optional[str] = None
    is_verified: bool = True
    needs_onboarding: bool = True
    created_at: datetime
    updated_at: datetime


class UserProfileResponse(pydantic.BaseModel):
    id: str
    email: str
    first_name: str
    last_name: str
    is_verified: bool = False
    needs_onboarding: bool = True
    created_at: datetime
    last_login: Optional[datetime] = None


class SessionResponse(pydantic.BaseModel):
    id: str
    device_name: Optional[str] = None
    platform: Optional[str] = None
    created_at: datetime
    last_used_at: datetime
    current: bool = False
