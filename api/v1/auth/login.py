from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from core.config import settings
from core.datetime_utils import utcnow
from core.exceptions import EmailNotVerifiedException
from core.security import burn_password_check, verify_password
from db.session import get_db
from schemas.user import UserLoginRequest, UserResponse
from services.auth_service import build_user_response, create_session, get_user_by_email

router = APIRouter(prefix="/login", tags=["auth"])


@router.post("", response_model=UserResponse)
def login(request: UserLoginRequest, db: Session = Depends(get_db)):
    """
    Authenticate a user and start a new session (access + refresh token pair).

    Each login is its own session, so signing in on a second device does not
    sign the first one out.

    Includes account lockout logic:
    - After MAX_LOGIN_ATTEMPTS failed attempts, account is locked for LOCKOUT_DURATION_MINUTES.
    - Failed attempt counter resets on successful login.
    """
    user = get_user_by_email(db, request.email)

    generic_invalid_credentials = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password.",
    )

    if not user:
        # Same response — and the same amount of work — as a wrong password,
        # so neither the body nor the timing reveals whether the email exists.
        burn_password_check(request.password)
        raise generic_invalid_credentials

    # ── Check account lockout ────────────────────────────────────────────
    now = utcnow()
    locked_until = user.locked_until

    if locked_until and locked_until > now:
        remaining = int((locked_until - now).total_seconds() // 60) + 1
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail=f"Account is temporarily locked. Try again in {remaining} minute(s).",
        )

    # Clear expired lockout
    if locked_until and locked_until <= now:
        user.locked_until = None
        user.login_attempts = "0"

    # ── Verify password ──────────────────────────────────────────────────
    if not verify_password(request.password, user.password):
        attempts = int(user.login_attempts or "0") + 1
        user.login_attempts = str(attempts)

        if attempts >= settings.MAX_LOGIN_ATTEMPTS:
            user.locked_until = now + timedelta(minutes=settings.LOCKOUT_DURATION_MINUTES)
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_423_LOCKED,
                detail=f"Too many failed attempts. Account locked for {settings.LOCKOUT_DURATION_MINUTES} minutes.",
            )

        db.commit()
        # Do not disclose exact attempts remaining — that detail helps an
        # attacker time/strategize a credential-stuffing run.
        raise generic_invalid_credentials

    # ── Account status checks (only reached with the correct password) ───
    if not user.is_verified:
        raise EmailNotVerifiedException()

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive",
        )

    # ── Success — reset attempts, issue tokens ───────────────────────────
    user.login_attempts = "0"
    user.locked_until = None
    user.last_login = now
    user.last_active_at = now

    device = request.device_info
    tokens = create_session(
        db,
        user,
        device_name=device.device_name if device else None,
        platform=device.platform if device else None,
    )
    db.refresh(user)

    return build_user_response(user, tokens)
