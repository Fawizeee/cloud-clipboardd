"""
Profile Routes
==============
GET    /api/v1/auth/profile — view current user's profile
PATCH  /api/v1/auth/profile — update first/last name
DELETE /api/v1/auth/profile — soft-delete account (GDPR erasure)
"""

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.orm import Session

from db.session import get_db
from db.models.user import User
from api.v1.auth.dependencies import get_current_user
from core.datetime_utils import utcnow
from schemas.user import UserProfileResponse, UserProfileUpdateRequest
from api.v1.websocket.manager import manager
from services.auth_service import revoke_all_sessions

router = APIRouter(prefix="/profile", tags=["auth"])


@router.get("", response_model=UserProfileResponse)
def get_profile(
    current_user: User = Depends(get_current_user),
):
    """Return the authenticated user's profile."""
    return UserProfileResponse(
        id=str(current_user.id),
        email=current_user.email,
        first_name=current_user.first_name,
        last_name=current_user.last_name,
        is_verified=current_user.is_verified,
        needs_onboarding=current_user.needs_onboarding,
        created_at=current_user.created_at,
        last_login=current_user.last_login,
    )


@router.patch("", response_model=UserProfileResponse)
def update_profile(
    body: UserProfileUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update the authenticated user's first and/or last name."""
    if body.first_name is not None:
        current_user.first_name = body.first_name.strip()
    if body.last_name is not None:
        current_user.last_name = body.last_name.strip()

    current_user.updated_at = utcnow()
    db.commit()
    db.refresh(current_user)

    return UserProfileResponse(
        id=str(current_user.id),
        email=current_user.email,
        first_name=current_user.first_name,
        last_name=current_user.last_name,
        is_verified=current_user.is_verified,
        needs_onboarding=current_user.needs_onboarding,
        created_at=current_user.created_at,
        last_login=current_user.last_login,
    )


@router.delete("")
def delete_account(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Soft-delete the authenticated user's account.

    Sets is_deleted=True and is_active=False and ends every session.

    NOTE: this deactivates the account but does not erase the stored data.
    A real GDPR "right to erasure" needs a purge job on top of this.
    """
    current_user.is_deleted = True
    current_user.is_active = False
    current_user.updated_at = utcnow()
    revoked = revoke_all_sessions(db, current_user)
    db.commit()

    background_tasks.add_task(manager.close_sessions, str(current_user.id), revoked)

    return {"success": True, "message": "Account deleted successfully"}
