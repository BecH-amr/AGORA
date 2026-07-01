import json
import logging
from collections import deque
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger("agora_server")


class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self.history = deque(maxlen=150)

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

    async def broadcast(self, message: dict[str, Any]):
        # Keep a rolling event log for reload persistence (exclude command logs).
        if message.get("type") != "command_log":
            self.history.append(message)

        payload = json.dumps(message)
        dead = []
        for connection in self.active_connections:
            try:
                await connection.send_text(payload)
            except Exception:
                dead.append(connection)
        # Prune sockets that failed so the list doesn't grow unbounded.
        for connection in dead:
            if connection in self.active_connections:
                self.active_connections.remove(connection)


manager = ConnectionManager()
