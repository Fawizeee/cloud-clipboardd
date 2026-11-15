"""
Token Refresh Route
===================
POST /api/v1/auth/refresh  — exchange a valid refresh token for a new token pair
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from core.config import settings
from db.session import get_db
from schemas.user import TokenRefreshRequest, TokenRefreshResponse
from services.auth_service import rotate_refresh_token

router = APIRouter(prefix="/refresh", tags=["auth"])


@router.post("", response_model=TokenRefreshResponse)
def refresh_access_token(body: TokenRefreshRequest, db: Session = Depends(get_db)):
    """
    Validate a refresh token and issue a new access token **and a new refresh
    token**.

    Refresh tokens are single-use: the one sent here stops working and the
    client must store the one returned. Re-using an old refresh token revokes
    the whole session, which limits the damage of a stolen token.
    """
    tokens = rotate_refresh_token(db, body.refresh_token)
    if tokens is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired or revoked refresh token. Please log in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return TokenRefreshResponse(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )
