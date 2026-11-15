"""
WebSocket Route
===============
WS /api/v1/ws

Authentication: send the access token either as an ``Authorization: Bearer``
header (preferred — native clients can set headers, and the token stays out
of URLs and access logs) or as ``?token=<access_token>`` for browser clients
that cannot set headers.

Supported client → server events
---------------------------------
clipboard_update  — client pushed a new clipboard item
sync_request      — client wants items since a given timestamp

Server → client events
-----------------------
connected             — connection confirmation
clipboard_updated     — a new item (from any device, REST or WebSocket)
clipboard_deleted     — an item was deleted
device_count          — number of this user's connected devices changed
sync_response         — response to a sync_request
error                 — error feedback for a bad message

An unauthenticated connection is accepted and immediately closed with code
4001, so clients can tell "bad token" apart from a network failure.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from api.v1.websocket.manager import WS_CLOSE_UNAUTHORIZED, manager
from core.datetime_utils import ensure_utc, utcnow
from db.models.user_session import UserSession
from db.session import session_scope
from schemas.clipboard import SaveClipboardRequest
from services import clipboard_service
from services.auth_service import authenticate_access_token

logger = logging.getLogger("cloud_clipboard")

router = APIRouter(tags=["websocket"])

_EPOCH = datetime.fromtimestamp(0, tz=timezone.utc)


# ── Blocking helpers (run in the threadpool, each with its own short session) ─

def _authenticate(token: str) -> Optional[tuple[str, str]]:
    """Return (user_id, session_id) for a valid access token of an active user."""
    with session_scope() as db:
        context = authenticate_access_token(db, token)
        if context is None or not context.user.is_active:
            return None
        return str(context.user.id), str(context.session.id)


def _session_is_live(session_id: str) -> bool:
    with session_scope() as db:
        return (
            db.query(UserSession.id)
            .filter(UserSession.id == uuid.UUID(session_id), UserSession.expires_at > utcnow())
            .first()
            is not None
        )


def _save_item(user_id: str, req: SaveClipboardRequest) -> dict:
    with session_scope() as db:
        saved = clipboard_service.create_clipboard_item_for_user_id(db, user_id, req)
        return clipboard_service.item_event_payload(saved, req.source_device_name)


def _items_since(user_id: str, since: datetime) -> list[dict]:
    with session_scope() as db:
        return clipboard_service.items_updated_since(db, user_id, since, limit=100)


def _extract_token(websocket: WebSocket, query_token: Optional[str]) -> Optional[str]:
    header = websocket.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return query_token


async def _send(websocket: WebSocket, event: str, data: dict) -> None:
    await websocket.send_text(json.dumps({"event": event, "data": data}, default=str))


# ── Endpoint ──────────────────────────────────────────────────────────────────

@router.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    token: Optional[str] = Query(None, description="JWT access token (fallback when headers cannot be set)"),
):
    """Authenticated WebSocket endpoint for real-time clipboard sync."""
    await websocket.accept()

    access_token = _extract_token(websocket, token)
    identity = await run_in_threadpool(_authenticate, access_token) if access_token else None
    if identity is None:
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Unauthorized: invalid or expired token")
        return

    user_id, session_id = identity
    manager.register(websocket, user_id, session_id)

    try:
        await _send(websocket, "connected", {
            "user_id": user_id,
            "message": "WebSocket connection established",
            "server_time": utcnow().isoformat(),
        })
        await manager.broadcast_device_count(user_id)

        while True:
            raw = await websocket.receive_text()

            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                await _send(websocket, "error", {"message": "Invalid JSON"})
                continue

            if not isinstance(message, dict):
                await _send(websocket, "error", {"message": "Message must be a JSON object"})
                continue

            # The session may have been revoked (logout, password change)
            # since the socket was opened.
            if not await run_in_threadpool(_session_is_live, session_id):
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Session revoked")
                break

            event = message.get("event")
            data = message.get("data") or {}
            if not isinstance(data, dict):
                await _send(websocket, "error", {"message": "'data' must be an object"})
                continue

            # ── clipboard_update ─────────────────────────────────────────────
            if event == "clipboard_update":
                try:
                    req = SaveClipboardRequest(
                        content=data.get("content", ""),
                        content_type=data.get("content_type", "text"),
                        source_device_name=data.get("source_device_name"),
                    )
                except ValidationError as exc:
                    first = exc.errors()[0]["msg"] if exc.errors() else "Invalid clipboard item"
                    await _send(websocket, "error", {"message": str(first).removeprefix("Value error, ")})
                    continue

                try:
                    payload = await run_in_threadpool(_save_item, user_id, req)
                except Exception:
                    # Never echo internal errors to the client.
                    logger.exception("WebSocket clipboard_update failed")
                    await _send(websocket, "error", {"message": "Could not save clipboard item"})
                    continue

                await manager.send_to_user(user_id, {"event": "clipboard_updated", "data": payload})

            # ── sync_request ─────────────────────────────────────────────────
            elif event == "sync_request":
                last_sync_raw = data.get("last_sync_timestamp")
                try:
                    last_sync = ensure_utc(datetime.fromisoformat(last_sync_raw)) if last_sync_raw else _EPOCH
                except (ValueError, TypeError):
                    last_sync = _EPOCH

                sync_timestamp = utcnow()
                items = await run_in_threadpool(_items_since, user_id, last_sync)
                await _send(websocket, "sync_response", {
                    "items": items,
                    "sync_timestamp": sync_timestamp.isoformat(),
                })

            # ── unknown event ─────────────────────────────────────────────────
            else:
                await _send(websocket, "error", {"message": f"Unknown event type: '{event}'"})

    except (WebSocketDisconnect, RuntimeError):
        # RuntimeError: the socket was closed server-side (session revoked).
        pass
    finally:
        manager.disconnect(websocket, user_id)
        await manager.broadcast_device_count(user_id)
