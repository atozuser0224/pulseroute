"""Single-leader automation runtime shared by the API daemon and worker process."""

from __future__ import annotations

import logging
import os
import socket
import threading
from typing import Any, Callable

from backend import hooks_store
from backend.config import settings

LOGGER = logging.getLogger("pulseroute.worker")


def lease_owner() -> str:
    explicit = os.getenv("AGENT_LEASE_OWNER", "").strip()
    return explicit or f"{socket.gethostname()}:{os.getpid()}"


def iter_automation_users() -> list[str | None]:
    users: list[str | None] = [None]
    try:
        users.extend(entry["id"] for entry in hooks_store.list_auth_users())
    except Exception as exc:
        LOGGER.warning("automation user list failed: %s", exc)
    return users


def run_automation_iteration(
    user_cycle: Callable[[str | None], dict[str, Any]],
    *,
    owner: str | None = None,
    ttl_seconds: float | None = None,
) -> dict[str, Any]:
    """Run one cycle for every user only when this process holds the leader lease."""
    leader = owner or lease_owner()
    ttl = settings.AUTOMATION_LEASE_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    if not hooks_store.acquire_leader_lease(leader, ttl):
        return {"ok": True, "leader": False, "owner": leader, "users": []}
    results: list[dict[str, Any]] = []
    for user_id in iter_automation_users():
        results.append(user_cycle(user_id))
    return {"ok": True, "leader": True, "owner": leader, "users": results}


def run_automation_loop(
    user_cycle: Callable[[str | None], dict[str, Any]],
    *,
    interval: float | None = None,
    initial_delay: float = 1.0,
    stop_event: threading.Event | None = None,
    owner: str | None = None,
) -> None:
    """Foreground loop used by ``python -m backend.worker``."""
    delay = settings.AUTOMATION_INTERVAL_SECONDS if interval is None else interval
    stop = stop_event or threading.Event()
    if initial_delay > 0 and stop.wait(initial_delay):
        return
    while not stop.is_set():
        try:
            run_automation_iteration(user_cycle, owner=owner)
        except Exception:
            LOGGER.exception("automation iteration failed")
        if stop.wait(max(1.0, float(delay))):
            break
