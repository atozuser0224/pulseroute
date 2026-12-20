"""Time triggers: convert due time-based conditions into durable hook events."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from backend import db, hooks_store
from backend.agent_core.events import TRIGGER_TIME


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(str(value)[:19].replace("Z", ""))


def collect_time_triggers(now: datetime | None = None) -> list[dict[str, Any]]:
    """Return trigger descriptors due at ``now`` without touching the queue."""
    current = (now or datetime.now()).replace(microsecond=0)
    today = current.strftime("%Y-%m-%d")
    blocks = db.get_schedule(date=today)
    triggers: list[dict[str, Any]] = []

    events = [
        b
        for b in blocks
        if b.get("flexibility") != "TRAVEL"
        and b.get("status") not in {"CANCELED", "COMPLETED"}
    ]
    for block in events:
        try:
            start = _parse_dt(str(block.get("start_time") or ""))
            end = _parse_dt(str(block.get("end_time") or ""))
        except Exception:
            continue
        mins_left = (start - current).total_seconds() / 60.0
        start_hm = start.strftime("%H:%M")

        if 0 < mins_left <= 90:
            triggers.append(
                {
                    "event_type": "time.departure_window",
                    "payload": {
                        "event_id": block.get("id"),
                        "minutes_left": round(mins_left, 1),
                    },
                    "dedupe_key": f"departure:{today}:{block.get('id')}:{start_hm}",
                }
            )

        checkpoint = ""
        if 0 < mins_left <= 10:
            checkpoint = "pre10"
        elif 10 < mins_left <= 30:
            checkpoint = "pre30"
        elif -10 < mins_left <= 0:
            checkpoint = "start"
        elif -30 <= mins_left <= -10:
            checkpoint = "late10"
        if checkpoint:
            triggers.append(
                {
                    "event_type": "time.adherence_check",
                    "payload": {
                        "event_id": block.get("id"),
                        "checkpoint": checkpoint,
                        "minutes_left": round(mins_left, 1),
                    },
                    "dedupe_key": f"adherence:{today}:{block.get('id')}:{start_hm}:{checkpoint}",
                }
            )

        ended_mins = (current - end).total_seconds() / 60.0
        if 0 <= ended_mins <= 30:
            triggers.append(
                {
                    "event_type": "time.event_ended",
                    "payload": {"event_id": block.get("id")},
                    "dedupe_key": f"ended:{today}:{block.get('id')}:{str(block.get('end_time') or '')[11:16]}",
                }
            )

    if events and 7 <= current.hour <= 9:
        triggers.append(
            {
                "event_type": "time.day_start",
                "payload": {"day": today},
                "dedupe_key": f"day_start:{today}",
            }
        )
    if 7 <= current.hour < 23 and current.hour % 2 == 0:
        triggers.append(
            {
                "event_type": "time.review",
                "payload": {"day": today},
                "dedupe_key": f"review:{today}:{current.hour // 2}",
            }
        )
    return triggers


def evaluate_time_hooks(now: datetime | None = None) -> list[dict[str, Any]]:
    """Enqueue due time triggers with dedupe and return newly created events."""
    created: list[dict[str, Any]] = []
    for trigger in collect_time_triggers(now):
        created.append(
            hooks_store.enqueue_hook_event(
                event_type=trigger["event_type"],
                payload=trigger["payload"],
                source=TRIGGER_TIME + "_hook",
                dedupe_key=trigger["dedupe_key"],
            )
        )
    return [e for e in created if not e.get("duplicate")]
