"""
Thread-safe asyncio Event Hub for streaming real-time device updates via Server-Sent Events (SSE).
Allows synchronous FastAPI routes, background workers, and the paho-mqtt thread to publish
non-blocking updates to all connected SSE clients for a given device_id.
"""

import asyncio
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi.encoders import jsonable_encoder


class RealtimeHub:
    """Thread-safe pub/sub hub bridging sync threads to asyncio SSE client queues."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._closing: bool = False
        self._subscribers: Dict[str, Set[asyncio.Queue]] = {}

    @property
    def is_closing(self) -> bool:
        with self._lock:
            return self._closing

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind the running FastAPI/uvicorn event loop on startup."""
        with self._lock:
            self._loop = loop
            self._closing = False

    def shutdown(self) -> None:
        """Mark hub as closing and wake all active SSE streams with a None sentinel."""
        with self._lock:
            self._closing = True
            loop = self._loop
            all_queues: List[asyncio.Queue] = []
            for queues in self._subscribers.values():
                all_queues.extend(queues)
            self._subscribers.clear()

        if not all_queues or loop is None or loop.is_closed():
            return

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is loop:
            self._put_sentinel(all_queues)
        else:
            try:
                loop.call_soon_threadsafe(self._put_sentinel, all_queues)
            except RuntimeError:
                pass

    def has_subscribers(self, device_id: str) -> bool:
        """Return True if at least one SSE client is actively listening for device_id."""
        with self._lock:
            return (not self._closing) and bool(self._subscribers.get(device_id))

    def subscribe(self, device_id: str) -> asyncio.Queue:
        """Register a new asyncio.Queue subscriber for device_id."""
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        with self._lock:
            if self._closing:
                q.put_nowait(None)
                return q
            self._subscribers.setdefault(device_id, set()).add(q)
        return q

    def unsubscribe(self, device_id: str, q: asyncio.Queue) -> None:
        """Remove an SSE subscriber queue and clean up empty device entries."""
        with self._lock:
            queues = self._subscribers.get(device_id)
            if queues is not None:
                queues.discard(q)
                if not queues:
                    self._subscribers.pop(device_id, None)

    def publish(self, device_id: str, event_type: str, data: Dict[str, Any]) -> None:
        """Publish an event to all subscribers of device_id from any thread."""
        with self._lock:
            if self._closing or self._loop is None or self._loop.is_closed():
                return
            loop = self._loop
            queues = list(self._subscribers.get(device_id, ()))

        if not queues:
            return

        msg = jsonable_encoder(
            {
                "event": event_type,
                "device_id": device_id,
                "sent_at": datetime.now(timezone.utc).isoformat(),
                **data,
            }
        )

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is loop:
            self._enqueue_on_loop(queues, msg)
        else:
            try:
                loop.call_soon_threadsafe(self._enqueue_on_loop, queues, msg)
            except RuntimeError:
                pass

    @staticmethod
    def _put_sentinel(queues: List[asyncio.Queue]) -> None:
        for q in queues:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass

    @staticmethod
    def _enqueue_on_loop(queues: List[asyncio.Queue], msg: Dict[str, Any]) -> None:
        for q in queues:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass


realtime_hub = RealtimeHub()
