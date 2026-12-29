from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)


class UpdateHub:
    """Broadcasts live trade and bot events to connected WebSocket UI clients."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    @property
    def client_count(self) -> int:
        return len(self._connections)

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    async def broadcast(self, event_type: str, data: Any) -> None:
        if not self._connections:
            return
        payload = {"type": event_type, "data": data}
        stale: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001
                stale.append(ws)
        for ws in stale:
            self._connections.discard(ws)


router = APIRouter(tags=["stream"])


@router.websocket("/ws/updates")
async def updates_websocket(websocket: WebSocket) -> None:
    container = websocket.app.state.container
    hub: UpdateHub = container.hub
    await hub.connect(websocket)
    try:
        status = container.engine.status(stream_connected=container.stream.connected)
        await websocket.send_json({"type": "status", "data": status.model_dump(mode="json")})
        while True:
            text = await websocket.receive_text()
            if text.strip().lower() == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        hub.disconnect(websocket)
