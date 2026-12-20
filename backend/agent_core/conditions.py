"""Event conditions evaluated once when a durable hook event is claimed.

Trigger detection stays cheap; this layer drops events that cannot change
anything (for example a location update with no upcoming event in 4 hours).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from backend import adherence, db
from backend.agent_core.events import AgentEvent


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(str(value)[:19].replace("Z", ""))


def upcoming_events(
    blocks: list[dict[str, Any]],
    now: datetime,
    horizon_hours: float = 4.0,
) -> list[dict[str, Any]]:
    horizon = now + timedelta(hours=horizon_hours)
    events: list[dict[str, Any]] = []
    for block in blocks:
        if block.get("flexibility") == "TRAVEL":
            continue
        if block.get("status") in {"CANCELED", "COMPLETED"}:
            continue
        try:
            start = _parse_dt(str(block.get("start_time") or ""))
        except Exception:
            continue
        if now <= start <= horizon:
            events.append(block)
    events.sort(key=lambda b: str(b.get("start_time") or ""))
    return events


def should_skip_event(event: dict[str, Any] | AgentEvent, now: datetime) -> tuple[bool, str]:
    """Return (skip, reason) for events that have no actionable context."""
    event_type = (
        event.event_type
        if isinstance(event, AgentEvent)
        else str(event.get("event_type") or "")
    )
    blocks = db.get_schedule()
    if event_type == "location.updated":
        if not adherence.has_active_events(blocks, now, horizon_hours=4.0):
            return True, "4시간 내 예정된 일정 없음"
    if event_type == "time.review":
        if not upcoming_events(blocks, now, horizon_hours=26.0):
            return True, "26시간 내 예정된 일정 없음"
    return False, ""
