"""Local JSON trace writer for agent decisions."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.config import settings


def _trace_relative_path(path: Path) -> str:
    try:
        return path.relative_to(settings.ROOT_DIR).as_posix()
    except ValueError:
        return f"{settings.TRACES_DIR.name}/{path.name}"


def save_trace(
    decision_id: str,
    notification: dict | None,
    profile: dict | None,
    tool_calls: list[dict],
    decision: dict,
    metadata: dict | None = None,
) -> str:
    """Persist one decision trace locally and return its repository-relative path."""
    # SILENT/NO_CHANGE dominate production traffic and traces were 30MB+/3days.
    # Keep them skipped by default; opt in only while debugging.
    decision_type = str((decision or {}).get("decision_type") or "")
    include_silent = os.getenv("TRACE_INCLUDE_SILENT", "").strip().lower() in {"1", "true", "yes"}
    if decision_type in {"SILENT", "NO_CHANGE"} and not include_silent:
        return ""
    settings.TRACES_DIR.mkdir(parents=True, exist_ok=True)

    created_at = datetime.now()
    filename = f"trace_{created_at.strftime('%Y%m%d_%H%M%S')}_{decision_id}.json"
    path = settings.TRACES_DIR / filename

    payload: dict[str, Any] = {
        "decision_id": decision_id,
        "created_at": created_at.strftime("%Y-%m-%dT%H:%M:%S"),
        "notification": notification,
        "profile": profile,
        "tool_calls": tool_calls,
        "decision": decision,
        "metadata": metadata or {},
    }

    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return _trace_relative_path(path)


def update_trace_outcome(
    trace_file_path: str,
    approval_status: str,
    reject_reason: str = "",
) -> None:
    """Persist the final approval/rejection outcome into an existing trace file."""
    if not trace_file_path:
        return

    raw = Path(trace_file_path)
    path = raw if raw.is_absolute() else settings.ROOT_DIR / raw
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return

    decision = payload.get("decision")
    if not isinstance(decision, dict):
        return
    decision["approval_status"] = approval_status
    decision["reject_reason"] = reject_reason
    payload["outcome_updated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    try:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        return


def load_trace(trace_file_path: str) -> dict | None:
    """Load a trace by absolute or repository-relative path; None when unavailable."""
    if not trace_file_path:
        return None

    raw = Path(trace_file_path)
    path = raw if raw.is_absolute() else settings.ROOT_DIR / raw

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
