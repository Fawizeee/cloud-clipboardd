"""
Clipboard Service
=================
Business logic for clipboard CRUD, deduplication, team sharing, and search.
All DB mutations go through this service so routes stay thin.
"""

from __future__ import annotations

import math
import uuid
from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, literal, or_, union_all
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from core.datetime_utils import utcnow
from db.models.clipboard import ClipboardItem
from db.models.folder import Folder
from db.models.shared_item import SharedItem
from db.models.team import Team, TeamMember
from db.models.user import User
from schemas.clipboard import (
    ClipboardItemResponse,
    PaginatedClipboardResponse,
    PaginationMeta,
    SaveClipboardRequest,
    SaveClipboardResponse,
    ShareClipboardRequest,
    UpdateClipboardRequest,
)


# ── helpers ───────────────────────────────────────────────────────────────────

def _to_response(item: ClipboardItem, shared_by: Optional[str] = None) -> ClipboardItemResponse:
    return ClipboardItemResponse(
        id=str(item.id),
        content=item.content,
        content_type=item.content_type,
        content_preview=item.content_preview,
        content_size=item.content_size,
        source_device_name=item.source_device_name,
        source_device_id=str(item.source_device_id) if item.source_device_id else None,
        folder_id=str(item.folder_id) if item.folder_id else None,
        is_favorite=bool(item.is_favorite),
        is_pinned=bool(item.is_pinned),
        is_private=bool(item.is_private),
        access_count=item.access_count or 0,
        shared_by=shared_by,
        created_at=item.created_at,
        updated_at=item.updated_at,
        expires_at=item.expires_at,
    )


def _live_filters(now: datetime) -> list:
    """Filters selecting items that are neither deleted nor expired."""
    return [
        ClipboardItem.is_deleted == False,  # noqa: E712
        or_(ClipboardItem.expires_at == None, ClipboardItem.expires_at > now),  # noqa: E711
    ]


def _pagination(page: int, limit: int, total: int) -> PaginationMeta:
    return PaginationMeta(
        page=page,
        limit=limit,
        total=total,
        total_pages=math.ceil(total / limit) if limit else 1,
    )


def _escape_like(term: str) -> str:
    """Escape LIKE wildcards so user input is matched literally."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _get_owned_item(db: Session, user_id, item_id: UUID) -> ClipboardItem:
    item = (
        db.query(ClipboardItem)
        .filter(
            ClipboardItem.id == item_id,
            ClipboardItem.user_id == user_id,
            *_live_filters(utcnow()),
        )
        .first()
    )
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clipboard item not found")
    return item


def _assert_folder_owned(db: Session, user_id, folder_id: Optional[UUID]) -> None:
    """A clipboard item may only be filed into one of the caller's own folders."""
    if folder_id is None:
        return
    exists = db.query(Folder.id).filter(Folder.id == folder_id, Folder.user_id == user_id).first()
    if not exists:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")


def item_event_payload(item: SaveClipboardResponse, source_device_name: Optional[str]) -> dict:
    """Payload of the ``clipboard_updated`` real-time event."""
    return {
        "id": item.id,
        "content": item.content,
        "content_type": item.content_type,
        "source_device_name": source_device_name,
        "created_at": item.created_at.isoformat(),
    }


# ── create ────────────────────────────────────────────────────────────────────

def create_clipboard_item_for_user_id(db: Session, user_id, req: SaveClipboardRequest) -> SaveClipboardResponse:
    """
    Save a clipboard item.

    Deduplicates against the user's most recent item: copying the same thing
    twice in a row (or the same copy arriving over both REST and WebSocket)
    refreshes the existing item instead of creating a second one.
    """
    if not isinstance(user_id, uuid.UUID):
        user_id = uuid.UUID(str(user_id))

    _assert_folder_owned(db, user_id, req.folder_id)

    now = utcnow()
    content_hash = ClipboardItem.compute_hash(req.content)

    latest = (
        db.query(ClipboardItem)
        .filter(ClipboardItem.user_id == user_id, *_live_filters(now))
        .order_by(ClipboardItem.created_at.desc())
        .first()
    )
    if latest and latest.content_hash == content_hash and latest.content_type == req.content_type:
        latest.updated_at = now
        db.commit()
        db.refresh(latest)
        item = latest
    else:
        item = ClipboardItem(
            content=req.content,
            content_type=req.content_type,
            content_hash=content_hash,
            content_preview=ClipboardItem.make_preview(req.content),
            content_size=len(req.content.encode("utf-8")),
            user_id=user_id,
            owner_type="user",
            owner_id=user_id,
            expires_at=req.expires_at,
            is_private=req.is_private,
            source_device_id=req.source_device_id,
            source_device_name=req.source_device_name,
            folder_id=req.folder_id,
            metadata_=req.metadata,
            created_at=now,
            updated_at=now,
        )
        db.add(item)
        db.commit()
        db.refresh(item)

    return SaveClipboardResponse(
        id=str(item.id),
        content=item.content,
        content_type=item.content_type,
        content_size=item.content_size,
        sync_status="synced",
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def create_clipboard_item(db: Session, current_user: User, req: SaveClipboardRequest) -> SaveClipboardResponse:
    return create_clipboard_item_for_user_id(db, current_user.id, req)


# ── read ──────────────────────────────────────────────────────────────────────

def _list_columns(shared_by):
    # Every column is explicitly labelled so both halves of the UNION expose
    # identically named columns.
    return (
        ClipboardItem.id.label("id"),
        ClipboardItem.content.label("content"),
        ClipboardItem.content_type.label("content_type"),
        ClipboardItem.content_preview.label("content_preview"),
        ClipboardItem.content_size.label("content_size"),
        ClipboardItem.source_device_name.label("source_device_name"),
        ClipboardItem.source_device_id.label("source_device_id"),
        ClipboardItem.folder_id.label("folder_id"),
        ClipboardItem.is_favorite.label("is_favorite"),
        ClipboardItem.is_pinned.label("is_pinned"),
        ClipboardItem.is_private.label("is_private"),
        ClipboardItem.access_count.label("access_count"),
        shared_by.label("shared_by"),
        ClipboardItem.created_at.label("created_at"),
        ClipboardItem.updated_at.label("updated_at"),
        ClipboardItem.expires_at.label("expires_at"),
    )


def get_personal_items(
    db: Session,
    current_user: User,
    page: int = 1,
    limit: int = 20,
    sort_order: str = "desc",
    content_type: Optional[str] = None,
    folder_id: Optional[UUID] = None,
) -> PaginatedClipboardResponse:
    """
    Returns the user's own clipboard items + items shared directly with them.

    Uses DB-level pagination (UNION + ORDER BY + LIMIT/OFFSET) to avoid
    loading all items into memory.
    """
    now = utcnow()

    # ── Sub-query 1: user's own items ─────────────────────────────────────
    own_q = db.query(*_list_columns(literal(None))).filter(
        ClipboardItem.user_id == current_user.id,
        *_live_filters(now),
    )
    if content_type:
        own_q = own_q.filter(ClipboardItem.content_type == content_type)
    if folder_id:
        own_q = own_q.filter(ClipboardItem.folder_id == folder_id)

    # ── Sub-query 2: items shared directly with user (user-to-user) ───────
    # Portable string concatenation (func.concat is not available on every
    # SQLite build).
    shared_by = literal("📨 ") + User.first_name + literal(" ") + User.last_name
    shared_q = (
        db.query(*_list_columns(shared_by))
        .join(SharedItem, SharedItem.clipboard_item_id == ClipboardItem.id)
        .join(User, SharedItem.shared_by_user_id == User.id)
        .filter(
            SharedItem.shared_with_user_id == current_user.id,
            SharedItem.shared_with_team_id == None,  # noqa: E711
            or_(SharedItem.expires_at == None, SharedItem.expires_at > now),  # noqa: E711
            *_live_filters(now),
        )
    )
    if content_type:
        shared_q = shared_q.filter(ClipboardItem.content_type == content_type)
    if folder_id:
        # Folders are personal: a shared item is never inside the recipient's folder.
        shared_q = shared_q.filter(literal(False))

    # ── UNION + sort + paginate at DB level ───────────────────────────────
    combined = union_all(own_q, shared_q).alias("combined")

    order_col = combined.c.created_at
    order_expr = order_col.asc() if sort_order.lower() == "asc" else order_col.desc()

    total = db.query(func.count()).select_from(combined).scalar() or 0
    rows = (
        db.query(combined)
        .order_by(order_expr, combined.c.id)
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )

    items = [
        ClipboardItemResponse(
            id=str(r.id),
            content=r.content,
            content_type=r.content_type,
            content_preview=r.content_preview,
            content_size=r.content_size,
            source_device_name=r.source_device_name,
            source_device_id=str(r.source_device_id) if r.source_device_id else None,
            folder_id=str(r.folder_id) if r.folder_id else None,
            is_favorite=bool(r.is_favorite),
            is_pinned=bool(r.is_pinned),
            is_private=bool(r.is_private),
            access_count=r.access_count or 0,
            shared_by=r.shared_by.strip() if r.shared_by else None,
            created_at=r.created_at,
            updated_at=r.updated_at,
            expires_at=r.expires_at,
        )
        for r in rows
    ]

    return PaginatedClipboardResponse(items=items, pagination=_pagination(page, limit, total))


def get_single_item(db: Session, current_user: User, item_id: UUID) -> ClipboardItemResponse:
    item = _get_owned_item(db, current_user.id, item_id)

    # Bump access count without touching updated_at (reading is not a change).
    item.access_count = (item.access_count or 0) + 1
    item.last_accessed = utcnow()
    flag_modified(item, "updated_at")  # keep the value: suppresses onupdate
    db.commit()
    db.refresh(item)

    return _to_response(item)


def get_team_items(
    db: Session,
    current_user: User,
    group_id: UUID,
    page: int = 1,
    limit: int = 20,
) -> PaginatedClipboardResponse:
    """Return clipboard items shared with a specific team/group.

    The user must be a member of the team.
    """
    membership = db.query(TeamMember).filter_by(team_id=group_id, user_id=current_user.id).first()
    if not membership:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this group")

    now = utcnow()
    base_query = (
        db.query(SharedItem, ClipboardItem, User)
        .join(ClipboardItem, SharedItem.clipboard_item_id == ClipboardItem.id)
        .join(User, SharedItem.shared_by_user_id == User.id)
        .filter(
            SharedItem.shared_with_team_id == group_id,
            or_(SharedItem.expires_at == None, SharedItem.expires_at > now),  # noqa: E711
            *_live_filters(now),
        )
    )

    total = base_query.count()
    shared_rows = (
        base_query
        .order_by(SharedItem.created_at.desc(), SharedItem.id)
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )

    responses = []
    for _shared, clip_item, sharer in shared_rows:
        shared_by_name = f"{sharer.first_name} {sharer.last_name}".strip() or sharer.email
        responses.append(_to_response(clip_item, shared_by=shared_by_name))

    return PaginatedClipboardResponse(items=responses, pagination=_pagination(page, limit, total))


def items_updated_since(db: Session, user_id, since: datetime, limit: int = 100) -> list[dict]:
    """Live items changed after ``since`` (oldest first), as JSON-ready dicts."""
    if not isinstance(user_id, uuid.UUID):
        user_id = uuid.UUID(str(user_id))
    items = (
        db.query(ClipboardItem)
        .filter(
            ClipboardItem.user_id == user_id,
            ClipboardItem.updated_at > since,
            *_live_filters(utcnow()),
        )
        .order_by(ClipboardItem.updated_at.asc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": str(i.id),
            "content": i.content,
            "content_type": i.content_type,
            "source_device_name": i.source_device_name,
            "created_at": i.created_at.isoformat(),
            "updated_at": i.updated_at.isoformat(),
        }
        for i in items
    ]


# ── update ────────────────────────────────────────────────────────────────────

def update_clipboard_item(
    db: Session,
    current_user: User,
    item_id: UUID,
    req: UpdateClipboardRequest,
) -> ClipboardItemResponse:
    item = _get_owned_item(db, current_user.id, item_id)

    if req.content is not None:
        item.content = req.content
        item.content_hash = ClipboardItem.compute_hash(req.content)
        item.content_preview = ClipboardItem.make_preview(req.content)
        item.content_size = len(req.content.encode("utf-8"))
    if req.is_favorite is not None:
        item.is_favorite = req.is_favorite
    if req.is_pinned is not None:
        item.is_pinned = req.is_pinned
    # folder_id distinguishes "not sent" (leave as is) from an explicit null
    # (move the item out of its folder).
    if "folder_id" in req.model_fields_set:
        _assert_folder_owned(db, current_user.id, req.folder_id)
        item.folder_id = req.folder_id

    item.updated_at = utcnow()
    db.commit()
    db.refresh(item)
    return _to_response(item)


# ── delete ────────────────────────────────────────────────────────────────────

def delete_clipboard_item(db: Session, current_user: User, item_id: UUID) -> dict:
    item = _get_owned_item(db, current_user.id, item_id)

    now = utcnow()
    item.is_deleted = True
    item.deleted_at = now
    item.updated_at = now  # so delta sync reports the deletion to other devices
    db.commit()
    return {"message": "Clipboard item deleted successfully"}


def clear_clipboard_items(db: Session, current_user: User) -> dict:
    """Soft-delete every live item the user owns. Items shared with them stay."""
    now = utcnow()
    deleted = (
        db.query(ClipboardItem)
        .filter(ClipboardItem.user_id == current_user.id, *_live_filters(now))
        .update(
            {
                ClipboardItem.is_deleted: True,
                ClipboardItem.deleted_at: now,
                ClipboardItem.updated_at: now,
            },
            synchronize_session=False,
        )
    )
    db.commit()
    return {"message": "Clipboard cleared", "deleted": deleted}


# ── share ─────────────────────────────────────────────────────────────────────

def share_clipboard_item(
    db: Session,
    current_user: User,
    req: ShareClipboardRequest,
) -> dict:
    if not req.share_with_email and not req.share_with_group:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Must provide email or group")

    # Verify the item belongs to the sharing user
    item = _get_owned_item(db, current_user.id, req.clipboard_item_id)

    recipient_id = None
    team_id = None

    if req.share_with_group:
        team = db.query(Team).filter(Team.name == req.share_with_group).first()
        # Only members may post into a team. Non-members get the same answer
        # as for a team that does not exist, so team names cannot be probed.
        is_member = team is not None and (
            db.query(TeamMember.id).filter_by(team_id=team.id, user_id=current_user.id).first() is not None
        )
        if not is_member:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
        team_id = team.id
        target_name = team.name

        # Avoid duplicate shares
        existing = db.query(SharedItem).filter_by(clipboard_item_id=item.id, shared_with_team_id=team_id).first()
        if existing:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Item already shared with this group")

    else:
        recipient = (
            db.query(User)
            .filter(
                func.lower(User.email) == req.share_with_email.strip().lower(),
                User.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if not recipient:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipient user not found")

        if recipient.id == current_user.id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot share with yourself")

        recipient_id = recipient.id
        target_name = recipient.email

        # Avoid duplicate shares
        existing = db.query(SharedItem).filter_by(clipboard_item_id=item.id, shared_with_user_id=recipient_id).first()
        if existing:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Item already shared with this user")

    shared = SharedItem(
        clipboard_item_id=item.id,
        shared_by_user_id=current_user.id,
        shared_with_user_id=recipient_id,
        shared_with_team_id=team_id,
        permission=req.permission,
    )
    db.add(shared)
    db.commit()
    return {"message": f"Item shared with {target_name} successfully"}


# ── search ────────────────────────────────────────────────────────────────────

def search_clipboard_items(
    db: Session,
    current_user: User,
    query: str,
    page: int = 1,
    limit: int = 20,
) -> PaginatedClipboardResponse:
    base_query = db.query(ClipboardItem).filter(
        ClipboardItem.user_id == current_user.id,
        ClipboardItem.content.ilike(f"%{_escape_like(query)}%", escape="\\"),
        *_live_filters(utcnow()),
    )
    total = base_query.count()
    items = (
        base_query
        .order_by(ClipboardItem.created_at.desc(), ClipboardItem.id)
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )

    return PaginatedClipboardResponse(
        items=[_to_response(i) for i in items],
        pagination=_pagination(page, limit, total),
    )
