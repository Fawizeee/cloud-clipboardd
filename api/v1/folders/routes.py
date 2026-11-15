"""
Folder Routes
=============
POST   /api/v1/folders          — create a folder
GET    /api/v1/folders          — list user's folders
PATCH  /api/v1/folders/{id}     — update folder
DELETE /api/v1/folders/{id}     — delete folder
"""

from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from db.session import get_db
from db.models.user import User
from api.v1.auth.dependencies import get_current_user
from schemas.folder import FolderCreateRequest, FolderUpdateRequest, FolderResponse
from services import folder_service

router = APIRouter(prefix="/folders", tags=["folders"])


@router.post("", response_model=FolderResponse, status_code=201)
def create_folder(
    req: FolderCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a new folder for organising clipboard items."""
    return folder_service.create_folder(db, current_user, req)


@router.get("", response_model=List[FolderResponse])
def list_folders(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all folders belonging to the authenticated user."""
    return folder_service.list_folders(db, current_user)


@router.patch("/{folder_id}", response_model=FolderResponse)
def update_folder(
    folder_id: UUID,
    req: FolderUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update a folder's name, description, color, icon, or sort order."""
    return folder_service.update_folder(db, current_user, folder_id, req)


@router.delete("/{folder_id}")
def delete_folder(
    folder_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete a folder. Items inside are un-assigned (not deleted)."""
    return folder_service.delete_folder(db, current_user, folder_id)
