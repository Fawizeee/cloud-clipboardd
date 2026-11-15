"""
WebSocket Connection Manager
============================
Maintains a registry of active WebSocket connections keyed by user_id.
A single user may have multiple concurrent connections (one per device),
and each connection remembers the auth session it was opened with so it can
be closed the moment that session is revoked.

NOTE: the registry lives in this process's memory. Running more than one
API process/instance requires a shared pub/sub (e.g. Redis) to fan events
out between them — until then, run the API as a single process.
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Tuple

from fastapi import WebSocket

# Close code sent when the session behind a socket is no longer valid.
WS_CLOSE_UNAUTHORIZED = 4001


class ConnectionManager:
    """WebSocket connection registry.

    All mutation happens on the single asyncio event loop, so no locking is
    needed.
    """

    def __init__(self) -> None:
        # user_id -> list of (websocket, session_id)
        self._connections: Dict[str, List[Tuple[WebSocket, Optional[str]]]] = defaultdict(list)

    def register(self, websocket: WebSocket, user_id: str, session_id: Optional[str] = None) -> None:
        """Track an already-accepted WebSocket."""
        self._connections[user_id].append((websocket, session_id))

    async def connect(self, websocket: WebSocket, user_id: str, session_id: Optional[str] = None) -> None:
        await websocket.accept()
        self.register(websocket, user_id, session_id)

    def disconnect(self, websocket: WebSocket, user_id: str) -> None:
        remaining = [entry for entry in self._connections.get(user_id, []) if entry[0] is not websocket]
        if remaining:
            self._connections[user_id] = remaining
        else:
            self._connections.pop(user_id, None)

    def connection_count(self, user_id: str) -> int:
        return len(self._connections.get(user_id, []))

    async def broadcast_device_count(self, user_id: str) -> None:
        await self.send_to_user(user_id, {
            "event": "device_count",
            "data": {"count": self.connection_count(user_id)},
        })

    async def send_to_user(self, user_id: str, data: dict) -> None:
        """Broadcast a JSON payload to all connections belonging to user_id."""
        payload = json.dumps(data, default=str)
        dead: List[WebSocket] = []
        for ws, _session_id in list(self._connections.get(user_id, [])):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws, user_id)

    async def send_to_users(self, user_ids: Iterable[str], data: dict) -> None:
        """Broadcast a JSON payload to all connections for multiple users."""
        for uid in user_ids:
            await self.send_to_user(uid, data)

    async def close_sessions(self, user_id: str, session_ids: Iterable[str]) -> None:
        """Close every socket that was opened with one of the given (revoked) sessions."""
        revoked = set(session_ids)
        if not revoked:
            return
        closed = False
        for ws, session_id in list(self._connections.get(user_id, [])):
            if session_id in revoked:
                self.disconnect(ws, user_id)
                closed = True
                try:
                    await ws.close(code=WS_CLOSE_UNAUTHORIZED, reason="Session revoked")
                except Exception:
                    pass
        if closed:
            await self.broadcast_device_count(user_id)

    @property
    def active_connection_count(self) -> int:
        return sum(len(sockets) for sockets in self._connections.values())

    @property
    def active_user_count(self) -> int:
        return len(self._connections)


# Singleton instance shared across the application
manager = ConnectionManager()
