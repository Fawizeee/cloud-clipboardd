"""
Password Reset Routes
=====================
POST /api/v1/auth/password-reset/request  — generate a reset token
POST /api/v1/auth/password-reset/confirm  — consume token, set new password
"""

from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from api.v1.websocket.manager import manager
from core.config import settings
from core.datetime_utils import utcnow
from core.security import generate_password_reset_token, hash_password, one_time_token_digest
from db.models.user import User
from db.session import get_db
from schemas.user import PasswordResetConfirmSchema, PasswordResetRequestSchema
from services.auth_service import get_user_by_email, revoke_all_sessions
from services.email_service import send_password_reset_email

router = APIRouter(prefix="/password-reset", tags=["auth"])


@router.post("/request")
def request_password_reset(
    body: PasswordResetRequestSchema,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """
    Generate a password-reset token for the given email address and email it
    to the user. The token is never returned in the API response — anyone who
    could read it directly from the response could take over the account.
    """
    # Always return the same response to avoid user-enumeration attacks
    generic_response = {
        "success": True,
        "message": "If that email is registered, a password reset code has been sent.",
    }

    user = get_user_by_email(db, body.email)
    if not user:
        return generic_response

    reset_token = generate_password_reset_token()
    # Shares the verification_token column; the "reset" purpose prefix keeps
    # the two flows from accepting each other's codes.
    user.verification_token = one_time_token_digest("reset", reset_token)
    user.verification_token_expires_at = utcnow() + timedelta(
        minutes=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES
    )
    db.commit()

    # Sent after the response so SMTP latency does not reveal that the email exists.
    background_tasks.add_task(
        send_password_reset_email, user.email, reset_token, settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES
    )
    return generic_response


@router.post("/confirm")
def confirm_password_reset(
    body: PasswordResetConfirmSchema,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """
    Validate the reset token and update the user's password.
    """
    user = (
        db.query(User)
        .filter(
            User.verification_token == one_time_token_digest("reset", body.token.strip()),
            User.is_deleted == False,  # noqa: E712
        )
        .first()
    )

    if not user or not user.verification_token_expires_at or user.verification_token_expires_at < utcnow():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token.",
        )

    now = utcnow()
    user.password = hash_password(body.new_password)
    user.last_password_change_at = now
    user.verification_token = None   # invalidate the token
    user.verification_token_expires_at = None
    # Receiving the reset email proves ownership of the address.
    user.is_verified = True
    user.is_active = True
    user.login_attempts = "0"
    user.locked_until = None
    # Invalidate every existing session — force re-login with the new password
    revoked = revoke_all_sessions(db, user)
    db.commit()

    background_tasks.add_task(manager.close_sessions, str(user.id), revoked)
    return {"success": True, "message": "Password has been reset successfully. Please log in."}
