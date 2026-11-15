"""
Email Verification Routes
=========================
POST /api/v1/auth/verify          — verify email with the 6-digit code
POST /api/v1/auth/resend-verify   — resend a new verification code
"""

from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from core.config import settings
from core.datetime_utils import utcnow
from core.security import constant_time_equals, generate_verification_token, one_time_token_digest
from db.session import get_db
from schemas.user import ResendVerificationRequest, VerifyEmailRequest
from services.auth_service import get_user_by_email
from services.email_service import send_verification_email

router = APIRouter(tags=["auth"])

_INVALID_CODE = "Invalid or expired verification code."


@router.post("/verify")
def verify_email(body: VerifyEmailRequest, db: Session = Depends(get_db)):
    """
    Confirm the user's email address using the 6-digit code emailed at registration.
    On success the user's account becomes active and is_verified is set to True.

    Unknown email, wrong code and expired code all return the same error so
    the endpoint cannot be used to discover which emails are registered.
    """
    user = get_user_by_email(db, body.email)
    invalid = HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_INVALID_CODE)

    if not user:
        raise invalid

    if user.is_verified:
        return {"success": True, "message": "Email already verified. You can log in."}

    expected = one_time_token_digest("verify", body.code.strip())
    if not constant_time_equals(user.verification_token, expected):
        raise invalid

    if not user.verification_token_expires_at or user.verification_token_expires_at < utcnow():
        raise invalid

    user.is_verified = True
    user.is_active = True
    user.verification_token = None  # invalidate the code
    user.verification_token_expires_at = None
    db.commit()

    return {"success": True, "message": "Email verified successfully. You can now log in."}


@router.post("/resend-verify")
def resend_verification(
    body: ResendVerificationRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """
    Generate a new 6-digit verification code and email it to the user.
    """
    # Avoid enumeration — always return the same response
    generic_response = {
        "success": True,
        "message": "If that email exists and is unverified, a new code has been sent.",
    }

    user = get_user_by_email(db, body.email)
    if not user or user.is_verified:
        return generic_response

    new_code = generate_verification_token()
    user.verification_token = one_time_token_digest("verify", new_code)
    user.verification_token_expires_at = utcnow() + timedelta(minutes=settings.VERIFICATION_CODE_EXPIRE_MINUTES)
    db.commit()

    background_tasks.add_task(
        send_verification_email, user.email, new_code, settings.VERIFICATION_CODE_EXPIRE_MINUTES
    )
    return generic_response
