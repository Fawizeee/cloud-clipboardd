"""
Change Password Route
=====================
POST /api/v1/auth/change-password — authenticated password change
"""

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from api.v1.auth.dependencies import get_current_user
from api.v1.websocket.manager import manager
from core.datetime_utils import utcnow
from core.security import hash_password, verify_password
from db.models.user import User
from db.session import get_db
from schemas.user import ChangePasswordRequest
from services.auth_service import revoke_all_sessions

router = APIRouter(prefix="/change-password", tags=["auth"])


@router.post("")
def change_password(
    body: ChangePasswordRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Change the authenticated user's password.

    Requires the current password for verification and a new password
    that meets the strength policy (validated in the schema). Every session
    of the account is ended, so all devices must log in again.
    """
    if not verify_password(body.current_password, current_user.password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )

    if body.current_password == body.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from current password",
        )

    current_user.password = hash_password(body.new_password)
    current_user.last_password_change_at = utcnow()
    revoked = revoke_all_sessions(db, current_user)
    db.commit()

    background_tasks.add_task(manager.close_sessions, str(current_user.id), revoked)
    return {"success": True, "message": "Password changed successfully. Please log in again."}
