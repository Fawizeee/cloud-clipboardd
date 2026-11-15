"""
Folder Service
==============
Business logic for folder CRUD operations.
"""

from __future__ import annotations

from typing import List
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from db.models.folder import Folder
from db.models.user import User
from core.datetime_utils import utcnow
from schemas.folder import FolderCreateRequest, FolderUpdateRequest, FolderResponse


def _to_response(folder: Folder) -> FolderResponse:
    return FolderResponse(
        id=str(folder.id),
        name=folder.name,
        description=folder.description,
        color=folder.color,
        icon=folder.icon,
        parent_id=str(folder.parent_id) if folder.parent_id else None,
        sort_order=folder.sort_order or 0,
        created_at=folder.created_at,
        updated_at=folder.updated_at,
    )


def create_folder(
    db: Session,
    current_user: User,
    req: FolderCreateRequest,
) -> FolderResponse:
    """Create a new folder for the authenticated user."""
    if req.parent_id is not None:
        parent = (
            db.query(Folder.id)
            .filter(Folder.id == req.parent_id, Folder.user_id == current_user.id)
            .first()
        )
        if not parent:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parent folder not found")

    # Check for duplicate name under same parent
    existing = (
        db.query(Folder)
        .filter(
            Folder.user_id == current_user.id,
            Folder.name == req.name,
            Folder.parent_id == req.parent_id,
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A folder with this name already exists in this location",
        )

    folder = Folder(
        user_id=current_user.id,
        name=req.name,
        description=req.description,
        color=req.color,
        icon=req.icon,
        parent_id=req.parent_id,
    )
    db.add(folder)
    db.commit()
    db.refresh(folder)
    return _to_response(folder)


def list_folders(db: Session, current_user: User) -> List[FolderResponse]:
    """List all folders belonging to the authenticated user."""
    folders = (
        db.query(Folder)
        .filter(Folder.user_id == current_user.id)
        .order_by(Folder.sort_order.asc(), Folder.name.asc())
        .all()
    )
    return [_to_response(f) for f in folders]


def update_folder(
    db: Session,
    current_user: User,
    folder_id: UUID,
    req: FolderUpdateRequest,
) -> FolderResponse:
    """Update an existing folder (name, description, color, icon, sort_order)."""
    folder = (
        db.query(Folder)
        .filter(Folder.id == folder_id, Folder.user_id == current_user.id)
        .first()
    )
    if not folder:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")

    if req.name is not None:
        folder.name = req.name
    if req.description is not None:
        folder.description = req.description
    if req.color is not None:
        folder.color = req.color
    if req.icon is not None:
        folder.icon = req.icon
    if req.sort_order is not None:
        folder.sort_order = req.sort_order

    folder.updated_at = utcnow()
    db.commit()
    db.refresh(folder)
    return _to_response(folder)


def delete_folder(db: Session, current_user: User, folder_id: UUID) -> dict:
    """Delete a folder. Clipboard items in this folder are un-assigned (folder_id set to NULL)."""
    folder = (
        db.query(Folder)
        .filter(Folder.id == folder_id, Folder.user_id == current_user.id)
        .first()
    )
    if not folder:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")

    # Un-assign clipboard items from this folder
    from db.models.clipboard import ClipboardItem
    db.query(ClipboardItem).filter(ClipboardItem.folder_id == folder_id).update(
        {ClipboardItem.folder_id: None}, synchronize_session=False
    )
    # Sub-folders move up to the top level rather than being orphaned.
    db.query(Folder).filter(Folder.parent_id == folder_id, Folder.user_id == current_user.id).update(
        {Folder.parent_id: None}, synchronize_session=False
    )

    db.delete(folder)
    db.commit()
    return {"message": "Folder deleted successfully"}
