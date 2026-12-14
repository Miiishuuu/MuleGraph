"""Shared FastAPI dependencies and thread-safe WebSocket alert broadcast hub."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from fastapi import Header, Request, WebSocket

from core.config import DEFAULT_ACTOR
from core.engine import Engine
from core.security import clean_text, json_safe
from core.uploads import UploadManager


class AlertHub:
    """Thread-safe WebSocket connection registry broadcasting live alerts from any thread."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def set_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        with self._lock:
            self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        with self._lock:
            self._clients.discard(ws)

    async def broadcast_event(self, payload: dict[str, Any]) -> None:
        with self._lock:
            clients = list(self._clients)
        if not clients:
            return
        safe_payload = json_safe(payload)
        dead: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_json(safe_payload)
            except Exception:
                dead.append(ws)
        if dead:
            with self._lock:
                for ws in dead:
                    self._clients.discard(ws)

    async def broadcast(self, alert: dict[str, Any]) -> None:
        await self.broadcast_event({"type": "alert", "alert": alert})

    def notify_event_from_thread(self, payload: dict[str, Any]) -> None:
        """Schedule async WebSocket event broadcast from synchronous engine threads."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(asyncio.create_task, self.broadcast_event(payload))
        except RuntimeError:
            pass

    def notify_from_thread(self, alert: dict[str, Any]) -> None:
        """Schedule async WebSocket alert broadcast from synchronous engine threads."""
        self.notify_event_from_thread({"type": "alert", "alert": alert})


def get_engine(request: Request) -> Engine:
    """Dependency returning the application Engine instance."""
    return request.app.state.engine


def get_hub(request: Request) -> AlertHub:
    """Dependency returning the application AlertHub instance."""
    return request.app.state.hub


def get_upload_manager(request: Request) -> UploadManager:
    """Dependency returning the application UploadManager instance."""
    return request.app.state.upload_manager


def get_actor(x_actor: str | None = Header(default=None, alias="X-Actor")) -> str:
    """Extract and sanitize optional X-Actor header (defaults to 'analyst')."""
    cleaned = clean_text(x_actor or "", 128)
    return cleaned if cleaned else DEFAULT_ACTOR
