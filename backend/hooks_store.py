"""Persistent event-hook queue and 24/7 automation configuration."""

from __future__ import annotations

import json
import uuid
from typing import Any

from backend import db

_AUTOMATION_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "auto_apply": True,
    "last_cycle_at": "",
    "last_event_at": "",
    "last_error": "",
    "last_result": "",
    "last_success_at": "",
}


def get_automation_config() -> dict[str, Any]:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT value FROM device_state WHERE key = 'automation_config'"
        ).fetchone()
    stored: dict[str, Any] = {}
    if row is not None:
        try:
            loaded = json.loads(row["value"])
            if isinstance(loaded, dict):
                stored = loaded
        except (TypeError, json.JSONDecodeError):
            stored = {}
    return {**_AUTOMATION_DEFAULTS, **stored}


def update_automation_config(patch: dict[str, Any]) -> dict[str, Any]:
    current = get_automation_config()
    merged = {**current, **{k: v for k, v in patch.items() if v is not None}}
    with db.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO device_state (key, value, updated_at) VALUES ('automation_config', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (json.dumps(merged, ensure_ascii=False), db.now_iso()),
        )
    return get_automation_config()


def list_auth_users() -> list[dict[str, Any]]:
    with db.get_auth_conn() as conn:
        rows = conn.execute(
            "SELECT id, username, display_name, settings_json, created_at FROM users ORDER BY created_at ASC"
        ).fetchall()
    users: list[dict[str, Any]] = []
    for row in rows:
        users.append(
            {
                "id": row["id"],
                "username": row["username"],
                "display_name": row["display_name"],
                "created_at": row["created_at"],
            }
        )
    return users


def _row_to_hook_event(row: Any) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        payload = {}
    return {
        "id": row["id"],
        "event_type": row["event_type"],
        "source": row["source"],
        "dedupe_key": row["dedupe_key"],
        "payload": payload if isinstance(payload, dict) else {},
        "status": row["status"],
        "decision_id": row["decision_id"],
        "result_summary": row["result_summary"],
        "error": row["error"],
        "created_at": row["created_at"],
        "processed_at": row["processed_at"],
        "attempts": int(row["attempts"] or 0),
        "next_attempt_at": row["next_attempt_at"] or "",
        "lease_owner": row["lease_owner"] or "",
    }


def enqueue_hook_event(
    event_type: str,
    payload: dict[str, Any] | None = None,
    source: str = "",
    dedupe_key: str = "",
) -> dict[str, Any]:
    event_id = f"hook_{uuid.uuid4().hex[:10]}"
    created = db.now_iso()
    body = json.dumps(payload or {}, ensure_ascii=False)
    with db.get_conn() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO hook_events (
                id, event_type, source, dedupe_key, payload_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
            """,
            (event_id, event_type, source, dedupe_key, body, created),
        )
        row = None
        if dedupe_key:
            row = conn.execute(
                "SELECT * FROM hook_events WHERE dedupe_key = ?", (dedupe_key,)
            ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM hook_events WHERE id = ?", (event_id,)
            ).fetchone()
    assert row is not None
    record = _row_to_hook_event(row)
    record["duplicate"] = record["id"] != event_id
    return record


def log_hook_event(
    event_type: str,
    payload: dict[str, Any] | None = None,
    source: str = "api",
    status: str = "DONE",
    decision_id: str = "",
    result_summary: str = "",
) -> dict[str, Any]:
    event = enqueue_hook_event(
        event_type=event_type,
        payload=payload,
        source=source,
        dedupe_key="",
    )
    return finish_hook_event(
        event["id"],
        status=status,
        decision_id=decision_id,
        result_summary=result_summary,
    )


def _stamp(value: Any) -> str:
    return value.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")


def claim_hook_events(
    limit: int = 3,
    owner: str = "",
    now: Any | None = None,
) -> list[dict[str, Any]]:
    """Lease up to ``limit`` due PENDING events, incrementing attempts."""
    from datetime import datetime, timedelta

    current = now or datetime.now()
    now_iso = _stamp(current)
    stale_cutoff = _stamp(current - timedelta(minutes=10))
    claimed: list[dict[str, Any]] = []
    with db.get_conn() as conn:
        conn.execute(
            """
            UPDATE hook_events
            SET status = 'PENDING', processed_at = '', lease_owner = ''
            WHERE status = 'PROCESSING' AND processed_at < ?
            """,
            (stale_cutoff,),
        )
        rows = conn.execute(
            """
            SELECT * FROM hook_events
            WHERE status = 'PENDING'
              AND (next_attempt_at = '' OR next_attempt_at <= ?)
            ORDER BY created_at ASC, rowid ASC
            LIMIT ?
            """,
            (now_iso, max(1, int(limit))),
        ).fetchall()
        for row in rows:
            cur = conn.execute(
                """
                UPDATE hook_events
                SET status = 'PROCESSING',
                    processed_at = ?,
                    attempts = attempts + 1,
                    lease_owner = ?
                WHERE id = ? AND status = 'PENDING'
                """,
                (now_iso, owner, row["id"]),
            )
            if cur.rowcount:
                fresh = conn.execute(
                    "SELECT * FROM hook_events WHERE id = ?", (row["id"],)
                ).fetchone()
                if fresh is not None:
                    claimed.append(_row_to_hook_event(fresh))
    return claimed


def finish_hook_event(
    event_id: str,
    status: str,
    decision_id: str = "",
    result_summary: str = "",
    error: str = "",
) -> dict[str, Any]:
    with db.get_conn() as conn:
        conn.execute(
            """
            UPDATE hook_events
            SET status = ?, decision_id = ?, result_summary = ?, error = ?,
                processed_at = ?, lease_owner = '', next_attempt_at = ''
            WHERE id = ?
            """,
            (
                status,
                decision_id,
                result_summary[:2000],
                error[:1000],
                db.now_iso(),
                event_id,
            ),
        )
        row = conn.execute(
            "SELECT * FROM hook_events WHERE id = ?", (event_id,)
        ).fetchone()
    assert row is not None
    return _row_to_hook_event(row)


def retry_hook_event(
    event_id: str,
    error: str = "",
    *,
    max_attempts: int | None = None,
    base_seconds: float | None = None,
    now: Any | None = None,
) -> dict[str, Any]:
    """Reschedule a failed event with exponential backoff, or fail it terminally."""
    from datetime import datetime, timedelta

    from backend.config import settings

    current = now or datetime.now()
    limit = max_attempts if max_attempts is not None else settings.HOOK_MAX_ATTEMPTS
    base = base_seconds if base_seconds is not None else settings.HOOK_RETRY_BASE_SECONDS
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM hook_events WHERE id = ?", (event_id,)).fetchone()
        assert row is not None
        attempts = int(row["attempts"] or 0)
        if attempts >= max(1, int(limit)):
            conn.execute(
                """
                UPDATE hook_events
                SET status = 'FAILED', error = ?, processed_at = ?,
                    lease_owner = '', next_attempt_at = ''
                WHERE id = ?
                """,
                (error[:1000], _stamp(current), event_id),
            )
        else:
            delay = min(300.0, max(0.0, float(base)) * (2 ** max(0, attempts - 1)))
            next_at = _stamp(current + timedelta(seconds=delay))
            conn.execute(
                """
                UPDATE hook_events
                SET status = 'PENDING', error = ?, processed_at = '',
                    lease_owner = '', next_attempt_at = ?
                WHERE id = ?
                """,
                (error[:1000], next_at, event_id),
            )
        fresh = conn.execute(
            "SELECT * FROM hook_events WHERE id = ?", (event_id,)
        ).fetchone()
    assert fresh is not None
    return _row_to_hook_event(fresh)


_LEADER_KEY = "automation_leader"


def acquire_leader_lease(
    owner: str,
    ttl_seconds: float = 45.0,
    *,
    now: Any | None = None,
) -> bool:
    """Acquire or renew the single-leader lease for automation cycles."""
    from datetime import datetime, timedelta

    current = now or datetime.now()
    now_iso = _stamp(current)
    expires_at = _stamp(current + timedelta(seconds=max(1.0, float(ttl_seconds))))
    with db.get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT value FROM device_state WHERE key = ?", (_LEADER_KEY,)
        ).fetchone()
        if row is not None:
            try:
                loaded = json.loads(row["value"])
            except (TypeError, json.JSONDecodeError):
                loaded = {}
            if (
                isinstance(loaded, dict)
                and str(loaded.get("owner") or "") != owner
                and str(loaded.get("expires_at") or "") > now_iso
            ):
                return False
        conn.execute(
            """
            INSERT INTO device_state (key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (
                _LEADER_KEY,
                json.dumps({"owner": owner, "expires_at": expires_at}, ensure_ascii=False),
                now_iso,
            ),
        )
    return True


def release_leader_lease(owner: str) -> None:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT value FROM device_state WHERE key = ?", (_LEADER_KEY,)
        ).fetchone()
        if row is None:
            return
        try:
            loaded = json.loads(row["value"])
        except (TypeError, json.JSONDecodeError):
            loaded = {}
        if isinstance(loaded, dict) and str(loaded.get("owner") or "") == owner:
            conn.execute("DELETE FROM device_state WHERE key = ?", (_LEADER_KEY,))


def list_hook_events(limit: int = 30, status: str | None = None) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        if status:
            rows = conn.execute(
                """
                SELECT * FROM hook_events WHERE status = ?
                ORDER BY created_at DESC, rowid DESC LIMIT ?
                """,
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM hook_events ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [_row_to_hook_event(r) for r in rows]
