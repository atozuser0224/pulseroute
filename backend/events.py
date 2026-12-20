"""In-process SSE fan-out for real-time PulseRoute state sync."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, AsyncIterator

_subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
_loop: asyncio.AbstractEventLoop | None = None
_lock = threading.Lock()


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Remember the serving event loop so threadpool endpoints can publish."""
    global _loop
    _loop = loop


def _channel_key(user_id: str | None) -> str:
    return str(user_id).strip() if user_id else "default"


async def subscribe(user_id: str | None = None) -> AsyncIterator[dict[str, Any]]:
    """Yield published payloads until the client disconnects."""
    key = _channel_key(user_id)
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=8)
    with _lock:
        _subscribers.setdefault(key, set()).add(queue)
    try:
        while True:
            try:
                payload = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                yield {"__keepalive__": True}
                continue
            yield payload
    finally:
        with _lock:
            bucket = _subscribers.get(key)
            if bucket is not None:
                bucket.discard(queue)
                if not bucket:
                    _subscribers.pop(key, None)


def _offer(queue: asyncio.Queue[dict[str, Any]], payload: dict[str, Any]) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(payload)
    except asyncio.QueueFull:
        pass


def publish(reason: str, state: dict[str, Any] | None = None, user_id: str | None = None) -> None:
    """Broadcast a state snapshot from any thread (sync endpoints included)."""
    loop = _loop
    if loop is None or loop.is_closed():
        return
    if user_id is None:
        try:
            from backend import db as _db
            user_id = _db.get_current_user_id()
        except Exception:
            user_id = None
    key = _channel_key(user_id)
    payload = {"reason": reason, "state": state or {}}
    with _lock:
        subscribers = list(_subscribers.get(key, ()))
    for queue in subscribers:
        try:
            loop.call_soon_threadsafe(_offer, queue, payload)
        except RuntimeError:
            return


def encode_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
