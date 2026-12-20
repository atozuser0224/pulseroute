"""Normalized agent event envelope and trigger taxonomy."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TRIGGER_NOTIFICATION = "notification"
TRIGGER_LOCATION = "location"
TRIGGER_TIME = "time"
TRIGGER_SCHEDULE = "schedule"
TRIGGER_USER = "user"
TRIGGER_EXTERNAL = "external"

_PREFIX_TRIGGERS: tuple[tuple[str, str], ...] = (
    ("notification.", TRIGGER_NOTIFICATION),
    ("location.", TRIGGER_LOCATION),
    ("time.", TRIGGER_TIME),
    ("schedule.", TRIGGER_SCHEDULE),
    ("phone.", TRIGGER_USER),
)

TRIGGER_LABELS: dict[str, str] = {
    TRIGGER_NOTIFICATION: "알림",
    TRIGGER_LOCATION: "위치",
    TRIGGER_TIME: "시간",
    TRIGGER_SCHEDULE: "일정 변경",
    TRIGGER_USER: "사용자 요청",
    TRIGGER_EXTERNAL: "외부 훅",
}


def trigger_kind(event_type: str) -> str:
    """Classify an event type into its trigger family."""
    value = str(event_type or "").strip().lower()
    for prefix, kind in _PREFIX_TRIGGERS:
        if value.startswith(prefix):
            return kind
    return TRIGGER_EXTERNAL


@dataclass(frozen=True)
class AgentEvent:
    """Uniform envelope for everything the agent reacts to."""

    id: str = ""
    event_type: str = ""
    trigger: str = TRIGGER_EXTERNAL
    source: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    dedupe_key: str = ""
    attempts: int = 0

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "AgentEvent":
        event_type = str(record.get("event_type") or "")
        raw_payload = record.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        return cls(
            id=str(record.get("id") or ""),
            event_type=event_type,
            trigger=trigger_kind(event_type),
            source=str(record.get("source") or ""),
            payload=payload,
            created_at=str(record.get("created_at") or ""),
            dedupe_key=str(record.get("dedupe_key") or ""),
            attempts=int(record.get("attempts") or 0),
        )
