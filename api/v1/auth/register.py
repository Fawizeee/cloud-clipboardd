"""
Registration Route
==================
POST /api/v1/auth/register — create a new user account
"""
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.config import settings
from core.datetime_utils import utcnow
from core.security import generate_verification_token, hash_password, one_time_token_digest
from db.models.user import User
from db.session import get_db
from schemas.user import UserRegisterRequest, UserResponse
from services.auth_service import build_user_response, create_session, get_user_by_email
from services.email_service import send_verification_email

router = APIRouter(prefix="/register", tags=["auth"])


@router.post("", response_model=UserResponse)
def register(
    body: UserRegisterRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """
    Register a new user account.

    Password strength is validated by the Pydantic schema (min 8 chars,
    at least one letter and one digit).

    If AUTO_ACTIVATE_USERS is True (dev mode), the account is immediately
    active and a session is returned. Otherwise a verification code is
    emailed, ``is_verified`` is false and ``token``/``refresh_token`` are
    null: the client must call /auth/verify and then /auth/login.
    """
    if get_user_by_email(db, body.email, include_deleted=True):
        raise HTTPException(status_code=400, detail="User already exists")

    verification_code = generate_verification_token()
    auto_activate = settings.AUTO_ACTIVATE_USERS

    user = User(
        email=body.email,
        password=hash_password(body.password),
        first_name=body.first_name.strip(),
        last_name=body.last_name.strip(),
        verification_token=None if auto_activate else one_time_token_digest("verify", verification_code),
        verification_token_expires_at=(
            None if auto_activate
            else utcnow() + timedelta(minutes=settings.VERIFICATION_CODE_EXPIRE_MINUTES)
        ),
        is_active=auto_activate,
        is_verified=auto_activate,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # Lost a race with a concurrent registration for the same email.
        db.rollback()
        raise HTTPException(status_code=400, detail="User already exists")
    db.refresh(user)

    if not auto_activate:
        background_tasks.add_task(
            send_verification_email,
            user.email, verification_code, settings.VERIFICATION_CODE_EXPIRE_MINUTES,
        )
        return build_user_response(user, None)

    tokens = create_session(db, user)
    db.refresh(user)
    return build_user_response(user, tokens)
