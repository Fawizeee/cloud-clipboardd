"""
Logout / Session Routes
=======================
POST   /api/v1/auth/logout          — end the current session (this device only)
POST   /api/v1/auth/logout-all      — end every session of the account
GET    /api/v1/auth/sessions        — list the account's active sessions
DELETE /api/v1/auth/sessions/{id}   — end one specific session
"""

from typing import List
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from api.v1.auth.dependencies import get_auth_context
from api.v1.websocket.manager import manager
from core.datetime_utils import utcnow
from db.models.user_session import UserSession
from db.session import get_db
from schemas.user import SessionResponse
from services.auth_service import AuthContext, revoke_all_sessions, revoke_session

router = APIRouter(tags=["auth"])


@router.post("/logout")
def logout(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
):
    """
    End the current session: its access and refresh tokens stop working
    immediately. Sessions on the user's other devices are not affected.
    """
    session_id = str(context.session.id)
    revoke_session(db, context.session)
    db.commit()

    background_tasks.add_task(manager.close_sessions, str(context.user.id), [session_id])
    return {"success": True, "message": "Logged out successfully"}


@router.post("/logout-all")
def logout_all(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
):
    """End every session of the account, on every device."""
    revoked = revoke_all_sessions(db, context.user)
    db.commit()

    background_tasks.add_task(manager.close_sessions, str(context.user.id), revoked)
    return {"success": True, "message": "Logged out of all devices"}


@router.get("/sessions", response_model=List[SessionResponse])
def list_sessions(
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
):
    """List the account's active sessions, most recently used first."""
    sessions = (
        db.query(UserSession)
        .filter(UserSession.user_id == context.user.id, UserSession.expires_at > utcnow())
        .order_by(UserSession.last_used_at.desc())
        .all()
    )
    return [
        SessionResponse(
            id=str(s.id),
            device_name=s.device_name,
            platform=s.platform,
            created_at=s.created_at,
            last_used_at=s.last_used_at,
            current=s.id == context.session.id,
        )
        for s in sessions
    ]


@router.delete("/sessions/{session_id}")
def revoke_one_session(
    session_id: UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
):
    """End one session of the account (e.g. sign out a lost device)."""
    session = (
        db.query(UserSession)
        .filter(UserSession.id == session_id, UserSession.user_id == context.user.id)
        .first()
    )
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    revoke_session(db, session)
    db.commit()

    background_tasks.add_task(manager.close_sessions, str(context.user.id), [str(session_id)])
    return {"success": True, "message": "Session revoked"}
