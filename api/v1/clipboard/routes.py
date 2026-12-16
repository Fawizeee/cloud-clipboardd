"""
Clipboard Routes
================
All clipboard endpoints — personal CRUD, team sharing, search, and file upload.

Every route is JWT-protected via get_current_user. User identity is never
taken from the request body — only from the bearer token.

Handlers are plain ``def`` on purpose: the database layer is synchronous, so
FastAPI runs them in its threadpool instead of blocking the event loop.
Real-time fan-out to the user's other devices is scheduled as a background
task, which runs back on the event loop after the response is sent.
"""

from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from api.v1.auth.dependencies import get_current_user
from api.v1.websocket.manager import manager
from db.models.user import User
from db.session import get_db
from schemas.clipboard import (
    VALID_CONTENT_TYPES,
    ClipboardItemResponse,
    PaginatedClipboardResponse,
    SaveClipboardRequest,
    SaveClipboardResponse,
    ShareClipboardRequest,
    UpdateClipboardRequest,
)
from services import clipboard_service
from services.team_service import TeamService

router = APIRouter(prefix="/clipboard", tags=["clipboard"])


# ── Personal clipboard ────────────────────────────────────────────────────────

@router.post("/personal", response_model=SaveClipboardResponse, status_code=status.HTTP_201_CREATED)
def save_clipboard(
    req: SaveClipboardRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Save a new clipboard item and push it to the user's other connected devices.

    Saving the same content twice in a row returns the existing item instead
    of creating a duplicate.
    """
    saved = clipboard_service.create_clipboard_item(db, current_user, req)
    background_tasks.add_task(
        manager.send_to_user,
        str(current_user.id),
        {
            "event": "clipboard_updated",
            "data": clipboard_service.item_event_payload(saved, req.source_device_name),
        },
    )
    return saved


@router.get("/personal", response_model=PaginatedClipboardResponse)
def get_clipboard(
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    limit: int = Query(20, ge=1, le=100, description="Items per page (max 100)"),
    sort_order: Literal["asc", "desc"] = Query("desc", description="Sort by creation date"),
    content_type: Optional[str] = Query(None, description="Filter by content type"),
    folder_id: Optional[UUID] = Query(None, description="Filter by folder UUID"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retrieve the authenticated user's personal clipboard items with pagination.

    Also includes items shared directly with the user by other users,
    marked with a `shared_by` field (e.g. "📨 John Doe").
    """
    if content_type is not None and content_type not in VALID_CONTENT_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid content type. Must be one of: {', '.join(sorted(VALID_CONTENT_TYPES))}",
        )
    return clipboard_service.get_personal_items(
        db, current_user, page=page, limit=limit,
        sort_order=sort_order, content_type=content_type, folder_id=folder_id,
    )


@router.delete("/personal")
def clear_clipboard(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete all of the authenticated user's clipboard items at once.

    Items other users shared with them are not affected. Connected devices
    receive a `clipboard_cleared` event.
    """
    result = clipboard_service.clear_clipboard_items(db, current_user)
    background_tasks.add_task(
        manager.send_to_user,
        str(current_user.id),
        {"event": "clipboard_cleared", "data": {}},
    )
    return result


@router.get("/personal/search", response_model=PaginatedClipboardResponse)
def search_clipboard(
    q: str = Query(..., min_length=1, max_length=200, description="Search query string"),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Case-insensitive substring search across the authenticated user's clipboard items."""
    return clipboard_service.search_clipboard_items(db, current_user, q, page=page, limit=limit)


@router.get("/personal/{item_id}", response_model=ClipboardItemResponse)
def get_clipboard_item(
    item_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retrieve a single clipboard item by ID (increments access count)."""
    return clipboard_service.get_single_item(db, current_user, item_id)


@router.patch("/personal/{item_id}", response_model=ClipboardItemResponse)
def update_clipboard_item(
    item_id: UUID,
    req: UpdateClipboardRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Partially update a clipboard item (content, favorite, pinned, folder)."""
    return clipboard_service.update_clipboard_item(db, current_user, item_id, req)


@router.delete("/personal/{item_id}")
def delete_clipboard_item(
    item_id: UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Soft-delete a clipboard item owned by the authenticated user."""
    result = clipboard_service.delete_clipboard_item(db, current_user, item_id)
    background_tasks.add_task(
        manager.send_to_user,
        str(current_user.id),
        {"event": "clipboard_deleted", "data": {"id": str(item_id)}},
    )
    return result


# ── Team (shared) clipboard ───────────────────────────────────────────────────

@router.get("/team", response_model=PaginatedClipboardResponse)
def get_team_clipboard(
    group_id: UUID = Query(..., description="UUID of the team/group to fetch clipboard items for"),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retrieve clipboard items shared with a specific team/group.

    The user must be a member of the team. Only items shared with this
    specific group are returned.
    """
    return clipboard_service.get_team_items(db, current_user, group_id=group_id, page=page, limit=limit)


@router.post("/team/share")
def share_clipboard_item(
    req: ShareClipboardRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Share one of your clipboard items.

    - Provide `share_with_email` to share directly with a user (appears in their personal clipboard).
    - Provide `share_with_group` (team name) to share with a group you are a member of
      (appears in the team clipboard).
    """
    result = clipboard_service.share_clipboard_item(db, current_user, req)
    if req.share_with_group:
        # Tell the team's other members to refresh their team feed.
        others = [
            uid for uid in TeamService.member_user_ids(db, req.share_with_group)
            if uid != str(current_user.id)
        ]
        background_tasks.add_task(
            manager.send_to_users,
            others,
            {"event": "team_item_shared", "data": {"team": req.share_with_group}},
        )
    return result


# ── File upload ───────────────────────────────────────────────────────────────

@router.post("/files", status_code=status.HTTP_501_NOT_IMPLEMENTED)
def upload_file(current_user: User = Depends(get_current_user)):
    """
    File clipboard items are not available yet.

    No object storage (S3/MinIO) is configured, so this endpoint answers
    501 instead of pretending the upload was stored. Wire a storage provider
    in here before enabling file uploads in a client.
    """
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="File uploads are not available: no storage backend is configured.",
    )
