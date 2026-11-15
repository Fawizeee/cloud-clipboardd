"""
Auth Service
============
Session and token lifecycle shared by the REST auth routes and the WebSocket
endpoint.

A session row is created per login, so one account can be signed in on many
devices at once (the whole point of a cross-device clipboard). Tokens carry
the session id; revoking a session is deleting its row.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from core.config import settings
from core.datetime_utils import utcnow
from core.security import (
    constant_time_equals,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_token,
)
from db.models.user import User
from db.models.user_session import UserSession
from schemas.user import UserResponse


@dataclass
class AuthContext:
    """The authenticated user together with the session the token belongs to."""
    user: User
    session: UserSession


@dataclass
class TokenPair:
    access_token: str
    refresh_token: str


def get_user_by_email(db: Session, email: str, include_deleted: bool = False) -> Optional[User]:
    """Case-insensitive email lookup."""
    query = db.query(User).filter(func.lower(User.email) == email.strip().lower())
    if not include_deleted:
        query = query.filter(User.is_deleted == False)  # noqa: E712
    return query.first()


def _parse_uuid(value) -> Optional[uuid.UUID]:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _issue_tokens(user: User, session: UserSession) -> TokenPair:
    claims = {"sub": str(user.id), "sid": str(session.id)}
    return TokenPair(create_access_token(claims), create_refresh_token(claims))


def create_session(
    db: Session,
    user: User,
    device_name: Optional[str] = None,
    platform: Optional[str] = None,
) -> TokenPair:
    """Start a new session for ``user`` and return its token pair. Commits."""
    now = utcnow()

    # Opportunistic clean-up of this user's expired sessions.
    db.query(UserSession).filter(
        UserSession.user_id == user.id, UserSession.expires_at <= now
    ).delete(synchronize_session=False)

    session = UserSession(
        id=uuid.uuid4(),
        user_id=user.id,
        refresh_token_hash="",
        device_name=device_name,
        platform=platform,
        created_at=now,
        last_used_at=now,
        expires_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
    )
    tokens = _issue_tokens(user, session)
    session.refresh_token_hash = hash_token(tokens.refresh_token)
    db.add(session)
    db.commit()
    return tokens


def authenticate_access_token(db: Session, token: str) -> Optional[AuthContext]:
    """
    Resolve an access token to its user + live session.

    Returns None for anything that should be a 401: bad signature, expired,
    wrong token type, unknown user, or a session that has been revoked.
    Inactive accounts are returned so the caller can answer 403 instead.
    """
    payload = decode_token(token)
    if not payload or payload.get("type") != "access":
        return None

    user_id = _parse_uuid(payload.get("sub"))
    session_id = _parse_uuid(payload.get("sid"))
    if not user_id or not session_id:
        return None

    row = (
        db.query(User, UserSession)
        .join(UserSession, UserSession.user_id == User.id)
        .filter(
            User.id == user_id,
            User.is_deleted == False,  # noqa: E712
            UserSession.id == session_id,
            UserSession.expires_at > utcnow(),
        )
        .first()
    )
    if not row:
        return None
    return AuthContext(user=row[0], session=row[1])


def rotate_refresh_token(db: Session, refresh_token: str) -> Optional[TokenPair]:
    """
    Exchange a refresh token for a new access + refresh pair.

    Refresh tokens are single-use. Presenting one that is valid but no longer
    current means it was already used — by the legitimate client or by a
    thief — so the whole session is revoked.
    """
    payload = decode_token(refresh_token)
    if not payload or payload.get("type") != "refresh":
        return None

    user_id = _parse_uuid(payload.get("sub"))
    session_id = _parse_uuid(payload.get("sid"))
    if not user_id or not session_id:
        return None

    session = (
        db.query(UserSession)
        .filter(UserSession.id == session_id, UserSession.user_id == user_id)
        .first()
    )
    if not session:
        return None

    now = utcnow()
    if session.expires_at <= now:
        db.delete(session)
        db.commit()
        return None

    if not constant_time_equals(session.refresh_token_hash, hash_token(refresh_token)):
        db.delete(session)
        db.commit()
        return None

    user = db.query(User).filter(User.id == user_id, User.is_deleted == False).first()  # noqa: E712
    if not user or not user.is_active:
        return None

    tokens = _issue_tokens(user, session)
    session.refresh_token_hash = hash_token(tokens.refresh_token)
    session.last_used_at = now
    session.expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    user.last_active_at = now
    db.commit()
    return tokens


def revoke_session(db: Session, session: UserSession) -> None:
    """Revoke one session. Does not commit."""
    db.delete(session)


def revoke_all_sessions(db: Session, user: User) -> list[str]:
    """Revoke every session of ``user``. Does not commit. Returns the revoked ids."""
    ids = [str(row.id) for row in db.query(UserSession.id).filter(UserSession.user_id == user.id)]
    db.query(UserSession).filter(UserSession.user_id == user.id).delete(synchronize_session=False)
    # Legacy single-session columns — no longer used, cleared for hygiene.
    user.token = None
    user.refresh_token = None
    return ids


def build_user_response(user: User, tokens: Optional[TokenPair]) -> UserResponse:
    return UserResponse(
        id=str(user.id),
        username=user.email,
        email=user.email,
        first_name=user.first_name or "",
        last_name=user.last_name or "",
        token=tokens.access_token if tokens else None,
        refresh_token=tokens.refresh_token if tokens else None,
        is_verified=bool(user.is_verified),
        needs_onboarding=user.needs_onboarding,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )
