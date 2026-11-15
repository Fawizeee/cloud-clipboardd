"""
FastAPI reusable dependencies for JWT-protected routes.

Extracts the bearer token from the Authorization header, resolves it to a
user and a live session, and returns them.
"""

from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from db.models.user import User
from db.session import get_db
from services.auth_service import AuthContext, authenticate_access_token

# auto_error=False so a missing header is a consistent 401 (not FastAPI's
# version-dependent default).
_bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_auth_context(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> AuthContext:
    """
    Resolve the bearer token to the authenticated user and their session.

    Raises HTTP 401 for missing/invalid/expired/revoked tokens, and HTTP 403
    for inactive accounts.
    """
    if credentials is None or not credentials.credentials:
        raise _unauthorized("Not authenticated")

    context = authenticate_access_token(db, credentials.credentials)
    if context is None:
        raise _unauthorized("Invalid, expired or revoked token. Please log in again.")

    if not context.user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is inactive")

    return context


def get_current_user(context: AuthContext = Depends(get_auth_context)) -> User:
    """The authenticated User (see ``get_auth_context``)."""
    return context.user
