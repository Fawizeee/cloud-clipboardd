"""
Sync Service
============
Provides sync-status queries and delta computation for device synchronisation.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Optional

from sqlalchemy.orm import Session

from core.datetime_utils import ensure_utc, utcnow
from db.models.clipboard import ClipboardItem
from db.models.device import Device
from db.models.sync_event import SyncEvent
from db.models.user import User
from schemas.device import DeviceStatusResponse
from schemas.sync import (
    SyncItem,
    SyncStatusResponse,
    SyncTriggerRequest,
    SyncTriggerResponse,
)

# A device is considered "online" if seen within the last 5 minutes
ONLINE_THRESHOLD_MINUTES = 5

# Hard cap per sync batch
SYNC_BATCH_LIMIT = 200


def get_sync_status(db: Session, current_user: User) -> SyncStatusResponse:
    # Pending sync events (not yet delivered to all targets)
    pending_count = (
        db.query(SyncEvent)
        .filter(
            SyncEvent.user_id == current_user.id,
            SyncEvent.status == "pending",
        )
        .count()
    )

    # Conflict detection is left as future work — report 0 for now
    conflict_count = 0

    # Last processed sync event timestamp
    last_event = (
        db.query(SyncEvent)
        .filter(
            SyncEvent.user_id == current_user.id,
            SyncEvent.status == "completed",
        )
        .order_by(SyncEvent.processed_at.desc())
        .first()
    )
    last_sync = last_event.processed_at if last_event else None

    # Device list with online/offline status
    devices = (
        db.query(Device)
        .filter(
            Device.user_id == current_user.id,
            Device.is_deleted == False,  # noqa: E712
        )
        .order_by(Device.last_seen.desc())
        .all()
    )

    threshold = utcnow() - timedelta(minutes=ONLINE_THRESHOLD_MINUTES)
    device_statuses = [
        DeviceStatusResponse(
            id=str(d.id),
            name=d.device_name,
            last_seen=d.last_seen,
            status="online" if (d.last_seen and d.last_seen >= threshold) else "offline",
        )
        for d in devices
    ]

    return SyncStatusResponse(
        last_sync=last_sync,
        pending_items=pending_count,
        conflict_items=conflict_count,
        devices=device_statuses,
    )


def trigger_sync(
    db: Session,
    current_user: User,
    req: SyncTriggerRequest,
) -> SyncTriggerResponse:
    """
    Return all clipboard items created, modified or deleted after
    ``last_sync_timestamp`` for this user, so the requesting device can catch up.
    """
    # Taken *before* the query: anything written while we are reading is then
    # picked up by the next sync instead of falling into a gap.
    sync_timestamp = utcnow()
    since = ensure_utc(req.last_sync_timestamp)

    items = (
        db.query(ClipboardItem)
        .filter(
            ClipboardItem.user_id == current_user.id,
            ClipboardItem.updated_at > since,
        )
        .order_by(ClipboardItem.updated_at.asc())
        .limit(SYNC_BATCH_LIMIT)
        .all()
    )

    sync_items: list[SyncItem] = []
    for item in items:
        expired = item.expires_at is not None and item.expires_at <= sync_timestamp
        if item.is_deleted or expired:
            action = "delete"
        elif item.created_at > since:
            action = "create"
        else:
            action = "update"
        sync_items.append(
            SyncItem(
                id=str(item.id),
                action=action,
                content_type=item.content_type,
                content=None if action == "delete" else item.content,
                created_at=item.created_at,
            )
        )

    # A full batch means there is more to fetch: hand back the timestamp of
    # the last item so the client continues from there on its next call.
    if len(items) == SYNC_BATCH_LIMIT:
        sync_timestamp = items[-1].updated_at

    sync_event = SyncEvent(
        user_id=current_user.id,
        source_device_id=_owned_device_id(db, current_user, req.device_id),
        event_type="sync",
        status="completed",
        processed_at=utcnow(),
    )
    db.add(sync_event)
    db.commit()

    return SyncTriggerResponse(
        sync_id=str(sync_event.id),
        items_to_sync=sync_items,
        sync_timestamp=sync_timestamp,
    )


def _owned_device_id(db: Session, user: User, value: str) -> Optional[uuid.UUID]:
    """The device id, if it is a registered device of this user; otherwise None."""
    try:
        device_id = uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None
    owned = db.query(Device.id).filter(Device.id == device_id, Device.user_id == user.id).first()
    return device_id if owned else None
