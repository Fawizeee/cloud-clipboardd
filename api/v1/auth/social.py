"""
Social Sign-in Route
====================
POST /api/v1/auth/social — sign in (or sign up) with a Google or Apple ID token.

Accounts are matched by the verified email in the token, so a person who
registered with a password and later taps "Continue with Google" with the
same address lands in the same account.
"""
from typing import Literal, Optional

import pydantic
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.datetime_utils import utcnow
from db.models.user import User
from db.session import get_db
from schemas.user import DeviceInfoSchema, UserResponse
from services.auth_service import build_user_response, create_session, get_user_by_email
from services.social_auth_service import ProviderNotConfigured, SocialTokenError, verify_id_token

router = APIRouter(prefix="/social", tags=["auth"])


class SocialLoginRequest(pydantic.BaseModel):
    provider: Literal["google", "apple"]
    id_token: str = Field(..., min_length=20, max_length=8192)
    # Apple only hands the user's name to the app, on the very first sign-in,
    # and never puts it in the token. Used only when creating the account.
    first_name: Optional[str] = Field(None, max_length=100)
    last_name: Optional[str] = Field(None, max_length=100)
    device_info: Optional[DeviceInfoSchema] = None


@router.post("", response_model=UserResponse)
def social_login(body: SocialLoginRequest, db: Session = Depends(get_db)):
    try:
        identity = verify_id_token(body.provider, body.id_token)
    except ProviderNotConfigured as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    except SocialTokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))

    now = utcnow()
    user = get_user_by_email(db, identity.email, include_deleted=True)

    if user and user.is_deleted:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account has been deleted.")

    if user is None:
        first = identity.given_name or (body.first_name or "").strip() or identity.email.split("@")[0]
        last = identity.family_name or (body.last_name or "").strip()
        user = User(
            email=identity.email,
            password=None,  # social-only account; can set one via password reset
            first_name=first[:100],
            last_name=last[:100],
            is_active=True,
            is_verified=True,
        )
        db.add(user)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            user = get_user_by_email(db, identity.email)
            if user is None:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Please try again.")
    elif not user.is_verified:
        # Someone registered this email with a password but never proved they
        # own it. The provider just did, so the verified owner takes over and
        # the unproven password is discarded (blocks account pre-hijacking).
        user.is_verified = True
        user.is_active = True
        user.password = None
        user.verification_token = None
        user.verification_token_expires_at = None
    elif not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is inactive")

    user.last_login = now
    user.last_active_at = now
    user.login_attempts = "0"
    user.locked_until = None

    device = body.device_info
    tokens = create_session(
        db,
        user,
        device_name=device.device_name if device else None,
        platform=device.platform if device else None,
    )
    db.refresh(user)
    return build_user_response(user, tokens)
