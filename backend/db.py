"""SQLite persistence layer for PulseRoute (6 core tables + seed reset)."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from backend.config import settings


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _shift_iso_datetime(value: str, days: int) -> str:
    if not value:
        return value
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return value
    return (parsed + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")


_current_user_id: ContextVar[str | None] = ContextVar("_current_user_id", default=None)
_initialized_user_dbs: set[str] = set()


def get_current_user_id() -> str | None:
    return _current_user_id.get()


def set_current_user_id(user_id: str | None) -> Token[str | None]:
    return _current_user_id.set(user_id)


def reset_current_user_id(token: Token[str | None]) -> None:
    _current_user_id.reset(token)


def get_user_data_dir() -> Path:
    base = settings.resolved_db_path.parent
    uid = get_current_user_id()
    d = (base / "users" / uid) if uid else base
    d.mkdir(parents=True, exist_ok=True)
    return d


def _db_path(db_path: Path | None = None) -> Path:
    if db_path is not None:
        return db_path
    uid = get_current_user_id()
    if uid:
        user_db = settings.resolved_db_path.parent / "users" / uid / "pulseroute.db"
        if uid not in _initialized_user_dbs:
            user_db.parent.mkdir(parents=True, exist_ok=True)
            is_new = not user_db.exists()
            with get_conn(user_db) as conn:
                _run_migrations(conn)
            if is_new:
                reset_db_empty(db_path=user_db)
            _initialized_user_dbs.add(uid)
        return user_db
    return settings.resolved_db_path


@contextmanager
def get_conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    path = _db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        if str(path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        yield conn
        conn.commit()
    finally:
        conn.close()


@contextmanager
def get_auth_conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    path = db_path or settings.resolved_db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        if str(path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        yield conn
        conn.commit()
    finally:
        conn.close()


def _ensure_schedule_columns(conn: sqlite3.Connection) -> None:
    cols = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(schedule_blocks)").fetchall()
    }
    if "travel_plan_json" not in cols:
        try:
            conn.execute(
                "ALTER TABLE schedule_blocks ADD COLUMN travel_plan_json TEXT NOT NULL DEFAULT '{}'"
            )
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise


def _ensure_chat_columns(conn: sqlite3.Connection) -> None:
    cols = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(chat_messages)").fetchall()
    }
    if "thought" not in cols:
        try:
            conn.execute(
                "ALTER TABLE chat_messages ADD COLUMN thought TEXT NOT NULL DEFAULT ''"
            )
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise


def _ensure_decision_columns(conn: sqlite3.Connection) -> None:
    cols = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(decisions)").fetchall()
    }
    if "decision_model_json" not in cols:
        try:
            conn.execute(
                "ALTER TABLE decisions ADD COLUMN decision_model_json TEXT NOT NULL DEFAULT '{}'"
            )
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise


def _ensure_hook_columns(conn: sqlite3.Connection) -> None:
    cols = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(hook_events)").fetchall()
    }
    additions = {
        "attempts": "ALTER TABLE hook_events ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
        "next_attempt_at": "ALTER TABLE hook_events ADD COLUMN next_attempt_at TEXT NOT NULL DEFAULT ''",
        "lease_owner": "ALTER TABLE hook_events ADD COLUMN lease_owner TEXT NOT NULL DEFAULT ''",
    }
    for column, statement in additions.items():
        if column not in cols:
            try:
                conn.execute(statement)
            except sqlite3.OperationalError as exc:
                # Two API processes can boot against the same SQLite file at once.
                if "duplicate column name" not in str(exc).lower():
                    raise
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_hook_events_status ON hook_events(status, next_attempt_at)"
    )


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS user_profiles (
    profile_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    preferred_transport TEXT NOT NULL,
    buffer_minutes INTEGER NOT NULL,
    protect_workout_same_day INTEGER NOT NULL DEFAULT 1,
    tone TEXT NOT NULL DEFAULT 'casual',
    is_active INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS schedule_blocks (
    id TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    title TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    flexibility TEXT NOT NULL,
    location_name TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    status TEXT NOT NULL,
    related_room TEXT NOT NULL DEFAULT '',
    travel_plan_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    package_name TEXT NOT NULL,
    room_title TEXT NOT NULL,
    sender TEXT NOT NULL,
    text TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    processed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    notification_id TEXT NOT NULL,
    decision_type TEXT NOT NULL,
    confidence REAL NOT NULL,
    reason TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    tool_calls_json TEXT NOT NULL,
    route_info_json TEXT,
    before_blocks_json TEXT NOT NULL,
    after_blocks_json TEXT NOT NULL,
    diff_summary TEXT NOT NULL,
    reply_draft TEXT NOT NULL,
    requires_approval INTEGER NOT NULL DEFAULT 0,
    approval_status TEXT NOT NULL DEFAULT 'N/A',
    reject_reason TEXT NOT NULL DEFAULT '',
    trace_file_path TEXT NOT NULL DEFAULT '',
    decision_model_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS action_history (
    id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL,
    action TEXT NOT NULL,
    user_feedback TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_events_json TEXT NOT NULL DEFAULT '[]',
    attached_decision_id TEXT,
    thought TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS device_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    settings_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_sessions (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS toss_records (
    id TEXT PRIMARY KEY,
    merchant TEXT NOT NULL,
    amount INTEGER NOT NULL DEFAULT 0,
    tx_type TEXT NOT NULL,
    place_hint TEXT NOT NULL DEFAULT '',
    raw_text TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS call_transcripts (
    id TEXT PRIMARY KEY,
    caller TEXT NOT NULL,
    duration_sec INTEGER NOT NULL DEFAULT 0,
    transcript_text TEXT NOT NULL,
    extracted_summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_memories (
    id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    fact TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'chat',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hook_events (
    id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    dedupe_key TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'PENDING',
    decision_id TEXT NOT NULL DEFAULT '',
    result_summary TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    processed_at TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL DEFAULT '',
    lease_owner TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_hook_events_dedupe
    ON hook_events(dedupe_key) WHERE dedupe_key != '';

CREATE TABLE IF NOT EXISTS phone_use_tasks (
    id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    conversation_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'PENDING',
    progress_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    analysis TEXT NOT NULL DEFAULT '',
    requested_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    claimed_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_phone_use_tasks_status
    ON phone_use_tasks(status, requested_at);

CREATE TABLE IF NOT EXISTS agent_alerts (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    decision_id TEXT NOT NULL DEFAULT '',
    dedupe_key TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    acknowledged INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_alerts_dedupe
    ON agent_alerts(dedupe_key) WHERE dedupe_key != '';
CREATE INDEX IF NOT EXISTS idx_agent_alerts_created
    ON agent_alerts(created_at, acknowledged);

CREATE TABLE IF NOT EXISTS push_tokens (
    token TEXT PRIMARY KEY,
    platform TEXT NOT NULL DEFAULT 'web',
    endpoint TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS teams (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    invite_code TEXT NOT NULL UNIQUE,
    owner_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS team_members (
    team_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    joined_at TEXT NOT NULL,
    PRIMARY KEY (team_id, user_id)
);

CREATE TABLE IF NOT EXISTS team_proposals (
    id TEXT PRIMARY KEY,
    team_id TEXT NOT NULL,
    created_by TEXT NOT NULL,
    title TEXT NOT NULL,
    date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    location_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'PROPOSED',
    created_at TEXT NOT NULL,
    confirmed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_team_proposals_team
    ON team_proposals(team_id, date);
"""


SCHEMA_VERSION = 5


def _run_migrations(conn: sqlite3.Connection) -> None:
    """Apply additive, idempotent schema setup and record the schema version."""
    current_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    conn.executescript(SCHEMA_SQL)
    _ensure_schedule_columns(conn)
    _ensure_hook_columns(conn)
    _ensure_chat_columns(conn)
    _ensure_decision_columns(conn)
    if current_version < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def init_db(db_path: Path | None = None) -> None:
    """Create all 6 tables if they do not exist, and seed if empty."""
    with get_conn(db_path) as conn:
        _run_migrations(conn)
        count = conn.execute("SELECT COUNT(*) FROM user_profiles").fetchone()[0]
    if count == 0:
        reset_db_from_seed(db_path)


def get_db_stats(db_path: Path | None = None) -> dict[str, Any]:
    """Small operational summary used by diagnostics and retention tests."""
    path = _db_path(db_path)
    size_bytes = path.stat().st_size if path.exists() else 0
    with get_conn(db_path) as conn:
        by_type = {
            str(row["decision_type"]): int(row["cnt"])
            for row in conn.execute(
                "SELECT decision_type, COUNT(*) AS cnt FROM decisions GROUP BY decision_type"
            ).fetchall()
        }
        pending = int(
            conn.execute(
                "SELECT COUNT(*) FROM decisions WHERE approval_status = 'PENDING'"
            ).fetchone()[0]
        )
        notifications = int(conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0])
        hook_events = int(conn.execute("SELECT COUNT(*) FROM hook_events").fetchone()[0])
    total = sum(by_type.values())
    silent = by_type.get("SILENT", 0) + by_type.get("NO_CHANGE", 0)
    return {
        "db_path": str(path),
        "db_size_bytes": size_bytes,
        "decisions_total": total,
        "decisions_by_type": by_type,
        "pending_decisions": pending,
        "silent_total": silent,
        "silent_ratio": round(silent / total, 3) if total else 0.0,
        "notifications_total": notifications,
        "hook_events_total": hook_events,
    }


def run_maintenance(
    retention_days: int | None = None,
    max_traces: int = 500,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Retain recent user-facing history and shrink noisy silent decisions/traces."""
    days = max(1, int(retention_days if retention_days is not None else 14))
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    cutoff_30 = (datetime.now() - timedelta(days=max(30, days))).strftime("%Y-%m-%dT%H:%M:%S")
    deleted_decisions = 0
    deleted_hooks = 0
    deleted_notifications = 0
    slimmed_decisions = 0
    with get_conn(db_path) as conn:
        cursor = conn.execute(
            "DELETE FROM decisions WHERE decision_type IN ('SILENT', 'NO_CHANGE') AND created_at < ?",
            (cutoff,),
        )
        deleted_decisions = int(cursor.rowcount or 0)
        cursor = conn.execute(
            "DELETE FROM hook_events WHERE status = 'SKIPPED' AND created_at < ?",
            (cutoff,),
        )
        deleted_hooks = int(cursor.rowcount or 0)
        cursor = conn.execute(
            "DELETE FROM notifications WHERE processed = 1 AND timestamp < ?",
            (cutoff_30,),
        )
        deleted_notifications = int(cursor.rowcount or 0)
        cursor = conn.execute(
            """
            UPDATE decisions
            SET tool_calls_json = '[]', before_blocks_json = '[]', after_blocks_json = '[]'
            WHERE decision_type IN ('SILENT', 'NO_CHANGE')
              AND (
                length(tool_calls_json) > 2048
                OR length(before_blocks_json) > 2048
                OR length(after_blocks_json) > 2048
              )
            """
        )
        slimmed_decisions = int(cursor.rowcount or 0)
        try:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error:
            pass

    vacuumed = False
    try:
        path = _db_path(db_path)
        size_bytes = path.stat().st_size if path.exists() else 0
        last_vacuum = get_device_state("last_vacuum_at", db_path=db_path)
        needs_vacuum = bool(
            deleted_decisions
            or slimmed_decisions
            or deleted_hooks
            or deleted_notifications
        )
        if not needs_vacuum and size_bytes > 5_000_000:
            if not isinstance(last_vacuum, str) or not last_vacuum:
                needs_vacuum = True
            else:
                try:
                    age = (datetime.now() - datetime.fromisoformat(last_vacuum[:19])).total_seconds()
                    needs_vacuum = age >= 86400
                except ValueError:
                    needs_vacuum = True
        if needs_vacuum:
            with get_conn(db_path) as conn:
                conn.commit()
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            set_device_state("last_vacuum_at", now_iso(), db_path=db_path)
            vacuumed = True
    except (sqlite3.Error, OSError):
        vacuumed = False

    deleted_traces = 0
    try:
        traces_dir = settings.TRACES_DIR
        trace_files = sorted(
            traces_dir.glob("trace_*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        cutoff_ts = (datetime.now() - timedelta(days=max(30, days))).timestamp()
        for index, path in enumerate(trace_files):
            try:
                too_old = path.stat().st_mtime < cutoff_ts
            except OSError:
                continue
            if index >= max(1, int(max_traces)) or too_old:
                try:
                    path.unlink()
                    deleted_traces += 1
                except OSError:
                    pass
    except Exception:
        pass
    return {
        "retention_days": days,
        "deleted_decisions": deleted_decisions,
        "deleted_hook_events": deleted_hooks,
        "deleted_notifications": deleted_notifications,
        "slimmed_decisions": slimmed_decisions,
        "deleted_traces": deleted_traces,
        "vacuumed": vacuumed,
    }


def _clear_room_archives(db_path: Path | None = None) -> None:
    """Remove per-room chat folders linked to the reset database."""
    if db_path is not None and str(db_path) == ":memory:":
        return
    try:
        from backend import people_graph, room_memory

        data_dir = db_path.parent if db_path is not None else None
        room_memory.clear_rooms(data_dir=data_dir)
        people_graph.clear_graph(data_dir=data_dir)
    except Exception:
        # A missing archive directory must never block a database reset.
        pass


def reset_db_empty(db_path: Path | None = None) -> None:
    """Clear all schedule blocks, notifications, decisions, history, and chat messages."""
    profiles_file = settings.DATA_DIR / "profiles.json"
    profiles = json.loads(profiles_file.read_text(encoding="utf-8"))

    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_schedule_columns(conn)
        _ensure_hook_columns(conn)
        _ensure_chat_columns(conn)
        for tbl in (
            "device_state",
            "hook_events",
            "phone_use_tasks",
            "agent_alerts",
            "push_tokens",
            "chat_messages",
            "action_history",
            "decisions",
            "notifications",
            "schedule_blocks",
            "user_profiles",
        ):
            conn.execute(f"DELETE FROM {tbl}")

        for p in profiles:
            conn.execute(
                """
                INSERT INTO user_profiles (
                    profile_id, name, preferred_transport, buffer_minutes,
                    protect_workout_same_day, tone, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p["profile_id"],
                    p["name"],
                    p["preferred_transport"],
                    int(p["buffer_minutes"]),
                    1 if p.get("protect_workout_same_day", True) else 0,
                    p.get("tone", "casual"),
                    1 if p.get("is_active", False) else 0,
                ),
            )
    _clear_room_archives(db_path)


def reset_db_from_seed(db_path: Path | None = None) -> None:
    """Reset all tables and reload seed profiles and initial schedule."""
    profiles_file = settings.DATA_DIR / "profiles.json"
    schedule_file = settings.DATA_DIR / "initial_schedule.json"

    profiles = json.loads(profiles_file.read_text(encoding="utf-8"))
    blocks = json.loads(schedule_file.read_text(encoding="utf-8"))

    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_schedule_columns(conn)
        _ensure_hook_columns(conn)
        _ensure_chat_columns(conn)
        for tbl in (
            "device_state",
            "hook_events",
            "phone_use_tasks",
            "agent_alerts",
            "push_tokens",
            "chat_messages",
            "action_history",
            "decisions",
            "notifications",
            "schedule_blocks",
            "user_profiles",
        ):
            conn.execute(f"DELETE FROM {tbl}")

        for p in profiles:
            conn.execute(
                """
                INSERT INTO user_profiles (
                    profile_id, name, preferred_transport, buffer_minutes,
                    protect_workout_same_day, tone, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p["profile_id"],
                    p["name"],
                    p["preferred_transport"],
                    int(p["buffer_minutes"]),
                    1 if p.get("protect_workout_same_day", True) else 0,
                    p.get("tone", "casual"),
                    1 if p.get("is_active", False) else 0,
                ),
            )

        seed_day = None
        for b in blocks:
            raw_day = str(b.get("date") or "").strip()
            if raw_day and seed_day is None:
                try:
                    seed_day = datetime.fromisoformat(raw_day).date()
                except ValueError:
                    seed_day = None
        day_offset = 0
        if seed_day is not None:
            day_offset = (datetime.now().date() - seed_day).days

        for b in blocks:
            shifted_date = b["date"]
            shifted_start = b["start_time"]
            shifted_end = b["end_time"]
            if day_offset:
                shifted_date = _shift_iso_datetime(
                    f"{b['date']}T00:00:00", day_offset
                )[:10]
                shifted_start = _shift_iso_datetime(b["start_time"], day_offset)
                shifted_end = _shift_iso_datetime(b["end_time"], day_offset)
            conn.execute(
                """
                INSERT INTO schedule_blocks (
                    id, date, title, start_time, end_time, flexibility,
                    location_name, lat, lng, status, related_room, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    b["id"],
                    shifted_date,
                    b["title"],
                    shifted_start,
                    shifted_end,
                    b["flexibility"],
                    b["location_name"],
                    float(b["lat"]),
                    float(b["lng"]),
                    b.get("status", "CONFIRMED"),
                    b.get("related_room", ""),
                    now_iso(),
                ),
            )

        conn.execute(
            """
            INSERT INTO chat_messages (
                id, role, content, tool_events_json, attached_decision_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                f"msg_{uuid.uuid4().hex[:10]}",
                "system_event",
                "초기 시간표 로드 완료 · 알림 대기 중",
                "[]",
                None,
                now_iso(),
            ),
        )
    _clear_room_archives(db_path)


def _row_to_profile(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "profile_id": row["profile_id"],
        "name": row["name"],
        "preferred_transport": row["preferred_transport"],
        "buffer_minutes": int(row["buffer_minutes"]),
        "protect_workout_same_day": bool(row["protect_workout_same_day"]),
        "tone": row["tone"],
        "is_active": bool(row["is_active"]),
    }


def _row_to_block(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "date": row["date"],
        "title": row["title"],
        "start_time": row["start_time"],
        "end_time": row["end_time"],
        "flexibility": row["flexibility"],
        "location_name": row["location_name"],
        "lat": float(row["lat"]),
        "lng": float(row["lng"]),
        "status": row["status"],
        "related_room": row["related_room"],
        "travel_plan": json.loads(row["travel_plan_json"] or "{}"),
        "updated_at": row["updated_at"],
    }


def _row_to_decision(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "notification_id": row["notification_id"],
        "decision_type": row["decision_type"],
        "confidence": float(row["confidence"]),
        "reason": row["reason"],
        "evidence": json.loads(row["evidence_json"] or "[]"),
        "tool_calls": json.loads(row["tool_calls_json"] or "[]"),
        "route_info": json.loads(row["route_info_json"]) if row["route_info_json"] else None,
        "before_blocks": json.loads(row["before_blocks_json"] or "[]"),
        "after_blocks": json.loads(row["after_blocks_json"] or "[]"),
        "diff_summary": row["diff_summary"],
        "reply_draft": row["reply_draft"],
        "requires_approval": bool(row["requires_approval"]),
        "approval_status": row["approval_status"],
        "reject_reason": row["reject_reason"],
        "trace_file_path": row["trace_file_path"],
        "decision_model": (
            json.loads(row["decision_model_json"]) or None
            if "decision_model_json" in row.keys() and row["decision_model_json"]
            else None
        ),
        "created_at": row["created_at"],
    }


def get_profiles(db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM user_profiles ORDER BY profile_id ASC"
        ).fetchall()
    return [_row_to_profile(r) for r in rows]


def get_active_profile(db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM user_profiles WHERE is_active = 1 LIMIT 1"
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM user_profiles ORDER BY profile_id ASC LIMIT 1"
            ).fetchone()
    return _row_to_profile(row) if row else None


def select_profile(profile_id: str, db_path: Path | None = None) -> dict[str, Any]:
    with get_conn(db_path) as conn:
        exists = conn.execute(
            "SELECT 1 FROM user_profiles WHERE profile_id = ?", (profile_id,)
        ).fetchone()
        if exists is None:
            raise ValueError(f"Unknown profile_id: {profile_id}")
        conn.execute("UPDATE user_profiles SET is_active = 0")
        conn.execute(
            "UPDATE user_profiles SET is_active = 1 WHERE profile_id = ?",
            (profile_id,),
        )
        row = conn.execute(
            "SELECT * FROM user_profiles WHERE profile_id = ?", (profile_id,)
        ).fetchone()
    assert row is not None
    return _row_to_profile(row)


def get_schedule_block(
    block_id: str, db_path: Path | None = None
) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM schedule_blocks WHERE id = ?", (block_id,)
        ).fetchone()
    return _row_to_block(row) if row else None


def get_schedule(date: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        if date:
            rows = conn.execute(
                "SELECT * FROM schedule_blocks WHERE date = ? ORDER BY start_time ASC",
                (date,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM schedule_blocks ORDER BY start_time ASC"
            ).fetchall()
    return [_row_to_block(r) for r in rows]


def upsert_schedule_blocks(
    blocks: list[dict[str, Any]],
    replace_all: bool = False,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    ts = now_iso()
    with get_conn(db_path) as conn:
        if replace_all:
            conn.execute("DELETE FROM schedule_blocks")
        for b in blocks:
            conn.execute(
                """
                INSERT INTO schedule_blocks (
                    id, date, title, start_time, end_time, flexibility,
                    location_name, lat, lng, status, related_room,
                    travel_plan_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    date = excluded.date,
                    title = excluded.title,
                    start_time = excluded.start_time,
                    end_time = excluded.end_time,
                    flexibility = excluded.flexibility,
                    location_name = excluded.location_name,
                    lat = excluded.lat,
                    lng = excluded.lng,
                    status = excluded.status,
                    related_room = excluded.related_room,
                    travel_plan_json = excluded.travel_plan_json,
                    updated_at = excluded.updated_at
                """,
                (
                    b["id"],
                    b["date"],
                    b["title"],
                    b["start_time"],
                    b["end_time"],
                    b["flexibility"],
                    b["location_name"],
                    float(b["lat"]),
                    float(b["lng"]),
                    b.get("status", "CONFIRMED"),
                    b.get("related_room", ""),
                    json.dumps(b.get("travel_plan") or {}, ensure_ascii=False),
                    b.get("updated_at") or ts,
                ),
            )
    return get_schedule(db_path=db_path)


def _normalize_iso_time(date_str: str, time_val: str) -> str:
    t = str(time_val or "").strip()
    if "T" in t:
        return t
    if ":" in t:
        parts = t.split(":")
        hh = parts[0].zfill(2)
        mm = parts[1][:2].zfill(2)
        return f"{date_str}T{hh}:{mm}:00"
    return t


def create_schedule_block(
    block: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any]:
    date_val = block["date"]
    record = {
        "id": block.get("id") or f"blk_{uuid.uuid4().hex[:10]}",
        "date": date_val,
        "title": block["title"],
        "start_time": _normalize_iso_time(date_val, block["start_time"]),
        "end_time": _normalize_iso_time(date_val, block["end_time"]),
        "flexibility": block.get("flexibility", "HARD"),
        "location_name": block["location_name"],
        "lat": float(block.get("lat", 0.0) or 0.0),
        "lng": float(block.get("lng", 0.0) or 0.0),
        "status": block.get("status", "CONFIRMED"),
        "related_room": block.get("related_room", ""),
        "travel_plan": block.get("travel_plan") or {},
        "updated_at": now_iso(),
    }
    upsert_schedule_blocks([record], db_path=db_path)
    created = get_schedule_block(record["id"], db_path=db_path)
    assert created is not None
    return created


def update_schedule_block(
    block_id: str,
    changes: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    existing = get_schedule_block(block_id, db_path=db_path)
    if existing is None:
        return None
    merged = dict(existing)
    for key, value in changes.items():
        if value is not None:
            merged[key] = value
    merged["id"] = block_id
    merged["updated_at"] = now_iso()
    upsert_schedule_blocks([merged], db_path=db_path)
    return get_schedule_block(block_id, db_path=db_path)


def delete_schedule_block(block_id: str, db_path: Path | None = None) -> bool:
    with get_conn(db_path) as conn:
        exists = conn.execute(
            "SELECT 1 FROM schedule_blocks WHERE id = ?", (block_id,)
        ).fetchone()
        if exists is None:
            return False
        conn.execute("DELETE FROM schedule_blocks WHERE id = ?", (block_id,))
        conn.execute(
            "DELETE FROM schedule_blocks WHERE id = ?",
            (f"blk_travel_{block_id}",),
        )
    return True


def set_device_location(
    lat: float,
    lng: float,
    accuracy: float | None = None,
    label: str = "현재 위치",
    db_path: Path | None = None,
    label_lat: float | None = None,
    label_lng: float | None = None,
    label_at: str | None = None,
) -> dict[str, Any]:
    record = {
        "lat": float(lat),
        "lng": float(lng),
        "accuracy": float(accuracy) if accuracy is not None else None,
        "label": label,
        "label_lat": float(label_lat) if label_lat is not None else None,
        "label_lng": float(label_lng) if label_lng is not None else None,
        "label_at": label_at,
        "updated_at": now_iso(),
    }
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO device_state (key, value, updated_at) VALUES ('user_location', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (json.dumps(record, ensure_ascii=False), record["updated_at"]),
        )
    return record


def get_device_location(db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT value, updated_at FROM device_state WHERE key = 'user_location'"
        ).fetchone()
    if row is None:
        return None
    try:
        record = json.loads(row["value"])
    except (TypeError, json.JSONDecodeError):
        return None
    record["updated_at"] = row["updated_at"]
    return record


def save_notification(
    payload: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any]:
    notif_id = payload.get("id") or f"ntf_{uuid.uuid4().hex[:10]}"
    timestamp = payload.get("timestamp") or now_iso()
    record = {
        "id": notif_id,
        "package_name": payload.get("package_name", "com.kakao.talk"),
        "room_title": payload["room_title"],
        "sender": payload["sender"],
        "text": payload["text"],
        "timestamp": timestamp,
        "processed": bool(payload.get("processed", False)),
    }
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO notifications (
                id, package_name, room_title, sender, text, timestamp, processed
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["id"],
                record["package_name"],
                record["room_title"],
                record["sender"],
                record["text"],
                record["timestamp"],
                1 if record["processed"] else 0,
            ),
        )
    return record


def mark_notification_processed(
    notification_id: str, db_path: Path | None = None
) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE notifications SET processed = 1 WHERE id = ?",
            (notification_id,),
        )


def find_recent_duplicate_notification(
    room_title: str,
    text: str,
    within_seconds: int = 60,
    exclude_id: str = "",
    db_path: Path | None = None,
) -> str:
    """Return a prior notification id with identical room/text inside the window."""
    room = str(room_title or "")
    body = str(text or "")
    if not body.strip():
        return ""
    now = datetime.now()
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, timestamp FROM notifications
            WHERE room_title = ? AND text = ? AND id != ?
            ORDER BY rowid DESC LIMIT 8
            """,
            (room, body, str(exclude_id or "")),
        ).fetchall()
    for row in rows:
        raw = str(row["timestamp"] or "").strip()
        if not raw:
            continue
        try:
            previous = datetime.fromisoformat(raw.replace("Z", "")[:19])
        except ValueError:
            continue
        if abs((now - previous).total_seconds()) <= max(1, int(within_seconds)):
            return str(row["id"])
    return ""


def find_recent_hold_in_room(
    room_title: str,
    within_seconds: int = 180,
    exclude_decision_id: str = "",
    db_path: Path | None = None,
) -> str:
    """Return an older pending HOLD decision id for the same chat room."""
    room = str(room_title or "").strip()
    if not room:
        return ""
    cutoff = (datetime.now() - timedelta(seconds=max(1, int(within_seconds)))).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
    with get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT d.id FROM decisions d
            JOIN notifications n ON n.id = d.notification_id
            WHERE d.decision_type = 'HOLD'
              AND d.approval_status IN ('N/A', 'PENDING')
              AND d.id != ?
              AND n.room_title = ?
              AND d.created_at >= ?
            ORDER BY d.created_at DESC LIMIT 1
            """,
            (str(exclude_decision_id or ""), room, cutoff),
        ).fetchone()
    return str(row["id"]) if row else ""


def get_notifications(
    limit: int = 50,
    room_title: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        if room_title:
            rows = conn.execute(
                "SELECT * FROM notifications WHERE room_title = ? ORDER BY timestamp DESC LIMIT ?",
                (room_title, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM notifications ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [
        {
            "id": r["id"],
            "package_name": r["package_name"],
            "room_title": r["room_title"],
            "sender": r["sender"],
            "text": r["text"],
            "timestamp": r["timestamp"],
            "processed": bool(r["processed"]),
        }
        for r in rows
    ]


_DEFAULT_USER_SETTINGS: dict[str, Any] = {
    "preferred_transport": "TRANSIT",
    "proactive_chat": True,
    "auto_route": True,
    "tone": "casual",
}


def _hash_password(password: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"{salt.hex()}${digest.hex()}"


def _verify_password(password: str, stored_hash: str) -> bool:
    if "$" not in stored_hash:
        return False
    salt_hex, expected_hex = stored_hash.split("$", 1)
    candidate = _hash_password(password, salt_hex)
    return hmac.compare_digest(candidate, f"{salt_hex}${expected_hex}")


def _public_user_row(row: sqlite3.Row) -> dict[str, Any]:
    raw_settings = json.loads(row["settings_json"] or "{}")
    merged_settings = {**_DEFAULT_USER_SETTINGS, **raw_settings}
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "settings": merged_settings,
        "created_at": row["created_at"],
    }


def _create_session_for_user(
    conn: sqlite3.Connection, user_id: str
) -> str:
    token = secrets.token_urlsafe(32)
    created = now_iso()
    expires = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
    conn.execute(
        """
        INSERT INTO user_sessions (token, user_id, created_at, expires_at)
        VALUES (?, ?, ?, ?)
        """,
        (token, user_id, created, expires),
    )
    return token


def create_user(
    username: str,
    password: str,
    display_name: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean_username = username.strip().lower()
    if len(clean_username) < 2:
        raise ValueError("아이디는 2자 이상이어야 합니다.")
    clean_name = display_name.strip() or username.strip()
    user_id = f"usr_{uuid.uuid4().hex[:10]}"
    pw_hash = _hash_password(password)
    created = now_iso()
    settings_json = json.dumps(_DEFAULT_USER_SETTINGS, ensure_ascii=False)

    with get_auth_conn(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM users WHERE username = ?", (clean_username,)
        ).fetchone()
        if existing:
            raise ValueError("이미 사용 중인 아이디입니다.")
        conn.execute(
            """
            INSERT INTO users (id, username, display_name, password_hash, settings_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, clean_username, clean_name, pw_hash, settings_json, created),
        )
        token = _create_session_for_user(conn, user_id)
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return {"token": token, "user": _public_user_row(row)}


def authenticate_user(
    username: str, password: str, db_path: Path | None = None
) -> dict[str, Any] | None:
    clean_username = username.strip().lower()
    with get_auth_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ?", (clean_username,)
        ).fetchone()
        if not row or not _verify_password(password, row["password_hash"]):
            return None
        token = _create_session_for_user(conn, row["id"])
    return {"token": token, "user": _public_user_row(row)}


def get_installed_plugins(db_path: Path | None = None) -> list[str]:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT value FROM device_state WHERE key = 'installed_plugins'"
        ).fetchone()
    if not row:
        return []
    try:
        data = json.loads(row["value"])
        return [str(x) for x in data] if isinstance(data, list) else []
    except Exception:
        return []


def set_plugin_installed(
    plugin_id: str,
    enabled: bool,
    db_path: Path | None = None,
) -> list[str]:
    current = get_installed_plugins(db_path=db_path)
    items = [p for p in current if p != plugin_id]
    if enabled:
        items.append(plugin_id)
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO device_state (key, value, updated_at)
            VALUES ('installed_plugins', ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (json.dumps(items, ensure_ascii=False), now_iso()),
        )
    return items


def save_toss_record(
    record: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any]:
    rec_id = record.get("id") or f"toss_{uuid.uuid4().hex[:10]}"
    created = record.get("created_at") or now_iso()
    item = {
        "id": rec_id,
        "merchant": str(record.get("merchant") or "알 수 없는 가맹점"),
        "amount": int(record.get("amount") or 0),
        "tx_type": str(record.get("tx_type") or "결제"),
        "place_hint": str(record.get("place_hint") or ""),
        "raw_text": str(record.get("raw_text") or ""),
        "created_at": created,
    }
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO toss_records (id, merchant, amount, tx_type, place_hint, raw_text, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item["id"],
                item["merchant"],
                item["amount"],
                item["tx_type"],
                item["place_hint"],
                item["raw_text"],
                item["created_at"],
            ),
        )
    return item


def get_toss_records(limit: int = 10, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM toss_records ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def save_call_transcript(
    record: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any]:
    rec_id = record.get("id") or f"call_{uuid.uuid4().hex[:10]}"
    created = record.get("created_at") or now_iso()
    item = {
        "id": rec_id,
        "caller": str(record.get("caller") or "통화 상대"),
        "duration_sec": int(record.get("duration_sec") or 0),
        "transcript_text": str(record.get("transcript_text") or ""),
        "extracted_summary": str(record.get("extracted_summary") or ""),
        "created_at": created,
    }
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO call_transcripts (id, caller, duration_sec, transcript_text, extracted_summary, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                item["id"],
                item["caller"],
                item["duration_sec"],
                item["transcript_text"],
                item["extracted_summary"],
                item["created_at"],
            ),
        )
    return item


def get_call_transcripts(limit: int = 10, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM call_transcripts ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def set_screen_context(
    text: str,
    source_app: str = "screen",
    db_path: Path | None = None,
) -> dict[str, Any]:
    payload = {
        "text": str(text or "").strip(),
        "source_app": str(source_app or "screen").strip(),
        "updated_at": now_iso(),
    }
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO device_state (key, value, updated_at)
            VALUES ('screen_context', ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (json.dumps(payload, ensure_ascii=False), payload["updated_at"]),
        )
    return payload


def get_screen_context(db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT value FROM device_state WHERE key = 'screen_context'"
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["value"])
    except Exception:
        return None


def _kst_now():
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=9)))


def get_device_state(key: str, db_path: Path | None = None) -> Any | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT value FROM device_state WHERE key = ?", (key,)
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["value"])
    except Exception:
        return None


def set_device_state(
    key: str, value: Any, db_path: Path | None = None
) -> Any | None:
    stored = json.dumps(value, ensure_ascii=False)
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO device_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (str(key), stored, now_iso()),
        )
    return value


def get_weekly_routines(db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT value FROM device_state WHERE key = 'weekly_routines'"
        ).fetchone()
    if not row:
        return []
    try:
        data = json.loads(row["value"])
        return data if isinstance(data, list) else []
    except Exception:
        return []


def evaluate_routines_and_completions(db_path: Path | None = None) -> list[dict[str, Any]]:
    """Auto-organize recurring weekly routines and mark elapsed blocks COMPLETED."""
    now_dt = _kst_now()
    today = now_dt.strftime("%Y-%m-%d")
    now_hhmm = now_dt.strftime("%H:%M")
    dow_ko = ["월", "화", "수", "목", "금", "토", "일"][now_dt.weekday()]

    blocks = get_schedule(date=today, db_path=db_path)
    existing_routines = {r.get("title"): r for r in get_weekly_routines(db_path=db_path) if r.get("title")}

    # Auto-insert recurring weekly routines for today's weekday into calendar if not present
    existing_titles_today = {str(b.get("title") or "").strip() for b in blocks}
    for title, r in list(existing_routines.items()):
        if r.get("weekday") == dow_ko and title not in existing_titles_today and r.get("start_time") and r.get("end_time"):
            loc_name = str(r.get("location_name") or "대학 캠퍼스")
            create_schedule_block(
                {
                    "date": today,
                    "title": title,
                    "start_time": r["start_time"],
                    "end_time": r["end_time"],
                    "flexibility": "HARD",
                    "location_name": loc_name,
                    "lat": 0.0,
                    "lng": 0.0,
                    "status": "CONFIRMED",
                    "related_room": "WEEKLY_ROUTINE",
                },
                db_path=db_path,
            )
    blocks = get_schedule(date=today, db_path=db_path)

    for blk in blocks:
        if blk.get("flexibility") == "TRAVEL" or blk.get("status") == "CANCELED":
            continue
        title = str(blk.get("title") or "").strip()
        start_s = str(blk.get("start_time") or "")
        end_s = str(blk.get("end_time") or "")
        start_hhmm = start_s[11:16] if "T" in start_s else start_s[:5]
        end_hhmm = end_s[11:16] if "T" in end_s else end_s[:5]

        # Auto-mark elapsed blocks as COMPLETED when current KST time passed end_time.
        # Keep a short grace period so adherence / time.event_ended can detect
        # missed events (fresh location away from the venue) before fallback completion.
        if end_hhmm and now_hhmm >= end_hhmm and blk.get("status") == "CONFIRMED":
            should_complete = True
            if end_s:
                try:
                    end_dt = datetime.fromisoformat(end_s[:19])
                    elapsed = now_dt.replace(tzinfo=None) - end_dt
                    if timedelta(0) <= elapsed < timedelta(minutes=30):
                        should_complete = False
                except ValueError:
                    pass
            if should_complete:
                update_schedule_block(blk["id"], {"status": "COMPLETED"}, db_path=db_path)
                blk["status"] = "COMPLETED"

        # Detect recurring/routine candidates (campus classes, workout, or repeated habits)
        is_routine_like = (
            blk.get("related_room") == "CAMPUS_PLUGIN"
            or any(k in title for k in ("수업", "세미나", "운동", "헬스", "미팅", "독서", "루틴"))
        )
        if is_routine_like and title:
            prev = existing_routines.get(title, {})
            existing_routines[title] = {
                "title": title,
                "weekday": prev.get("weekday") or dow_ko,
                "start_time": start_hhmm or prev.get("start_time") or "",
                "end_time": end_hhmm or prev.get("end_time") or "",
                "location_name": blk.get("location_name") or prev.get("location_name") or "",
                "completed_today": blk.get("status") == "COMPLETED",
            }

    routines_list = list(existing_routines.values())[:8]
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO device_state (key, value, updated_at)
            VALUES ('weekly_routines', ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (json.dumps(routines_list, ensure_ascii=False), now_iso()),
        )
    return routines_list


def get_user_persona(db_path: Path | None = None) -> dict[str, Any]:
    defaults = {
        "name": "",
        "age": "",
        "gender": "남성",
        "school": "",
        "major": "",
        "home_area": "",
        "memo": "",
        "onboarding_started": "",
        "onboarding_done": "",
        "onboarding_answered": "",
        "onboarding_skipped": "",
        "onboarding_turns": "0",
        "updated_at": "",
    }
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT value, updated_at FROM device_state WHERE key = 'user_persona'"
        ).fetchone()
    if row is None:
        return defaults
    try:
        parsed = json.loads(row["value"])
        if isinstance(parsed, dict):
            defaults.update({k: str(v or "") for k, v in parsed.items() if k in defaults})
    except (TypeError, json.JSONDecodeError):
        pass
    defaults["updated_at"] = str(row["updated_at"] or "")
    return defaults


def save_user_persona(updates: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    current = get_user_persona(db_path=db_path)
    allowed = (
        "name",
        "age",
        "gender",
        "school",
        "major",
        "home_area",
        "memo",
        "onboarding_started",
        "onboarding_done",
        "onboarding_answered",
        "onboarding_skipped",
        "onboarding_turns",
    )
    for key in allowed:
        if key in updates and updates[key] is not None:
            val = str(updates[key]).strip()
            if val or updates.get("_allow_empty"):
                current[key] = val
    ts = now_iso()
    current["updated_at"] = ts
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO device_state (key, value, updated_at)
            VALUES ('user_persona', ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (json.dumps(current, ensure_ascii=False), ts),
        )
    return current


def update_active_profile_transport(
    transport: str, db_path: Path | None = None
) -> dict[str, Any] | None:
    """Update the active profile's preferred transport for conversational onboarding."""
    mode = str(transport or "").strip().upper()
    if mode not in {"TRANSIT", "TAXI_ALLOWED"}:
        return None
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM user_profiles WHERE is_active = 1 LIMIT 1"
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM user_profiles ORDER BY profile_id ASC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE user_profiles SET preferred_transport = ? WHERE profile_id = ?",
            (mode, row["profile_id"]),
        )
        updated = conn.execute(
            "SELECT * FROM user_profiles WHERE profile_id = ?", (row["profile_id"],)
        ).fetchone()
    return _row_to_profile(updated) if updated else None


def get_user_memories(
    limit: int = 40,
    query: str = "",
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    q = (query or "").strip().lower()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_memories (
                id TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                fact TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'chat',
                updated_at TEXT NOT NULL
            )
            """
        )
        rows = conn.execute(
            "SELECT id, category, fact, source, updated_at FROM user_memories ORDER BY updated_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    items = [dict(r) for r in rows]
    if q:
        items = [it for it in items if q in str(it.get("fact", "")).lower() or q in str(it.get("category", "")).lower()]
    return items


def upsert_user_memory(
    category: str,
    fact: str,
    source: str = "chat",
    replaces_id: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean_cat = (category or "기타").strip()[:20] or "기타"
    clean_fact = (fact or "").strip()
    if not clean_fact:
        raise ValueError("fact is empty")
    ts = now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_memories (
                id TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                fact TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'chat',
                updated_at TEXT NOT NULL
            )
            """
        )
        if replaces_id:
            conn.execute("DELETE FROM user_memories WHERE id = ?", (replaces_id.strip(),))
        existing = conn.execute(
            "SELECT id FROM user_memories WHERE category = ? AND fact = ?",
            (clean_cat, clean_fact),
        ).fetchone()
        if existing:
            mem_id = str(existing["id"])
            conn.execute(
                "UPDATE user_memories SET source = ?, updated_at = ? WHERE id = ?",
                (source, ts, mem_id),
            )
        else:
            mem_id = f"mem_{uuid.uuid4().hex[:10]}"
            conn.execute(
                "INSERT INTO user_memories (id, category, fact, source, updated_at) VALUES (?, ?, ?, ?, ?)",
                (mem_id, clean_cat, clean_fact, source, ts),
            )
    return {"id": mem_id, "category": clean_cat, "fact": clean_fact, "source": source, "updated_at": ts}


def delete_user_memory(memory_id: str, db_path: Path | None = None) -> bool:
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM user_memories WHERE id = ?", (memory_id,))
        return cur.rowcount > 0


def get_user_by_token(
    token: str, db_path: Path | None = None
) -> dict[str, Any] | None:
    clean_token = (token or "").strip()
    if not clean_token:
        return None
    with get_auth_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT u.* FROM user_sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token = ? AND s.expires_at > ?
            """,
            (clean_token, now_iso()),
        ).fetchone()
    if not row:
        return None
    return _public_user_row(row)


def delete_session(token: str, db_path: Path | None = None) -> None:
    clean_token = (token or "").strip()
    if not clean_token:
        return
    with get_auth_conn(db_path) as conn:
        conn.execute("DELETE FROM user_sessions WHERE token = ?", (clean_token,))


def update_user_settings(
    user_id: str,
    patch: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    with get_auth_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        current = json.loads(row["settings_json"] or "{}")
        merged = {**_DEFAULT_USER_SETTINGS, **current}
        for k, v in patch.items():
            if v is not None:
                merged[k] = v
        conn.execute(
            "UPDATE users SET settings_json = ? WHERE id = ?",
            (json.dumps(merged, ensure_ascii=False), user_id),
        )
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _public_user_row(updated)


def upsert_google_user(
    email: str,
    name: str,
    sub: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean_username = (email or f"google_{sub}").strip().lower()
    clean_name = (name or clean_username.split("@")[0]).strip()
    with get_auth_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ?", (clean_username,)
        ).fetchone()
        if not row:
            user_id = f"usr_{uuid.uuid4().hex[:10]}"
            pw_hash = _hash_password(secrets.token_urlsafe(24))
            created = now_iso()
            settings_json = json.dumps(_DEFAULT_USER_SETTINGS, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO users (id, username, display_name, password_hash, settings_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, clean_username, clean_name, pw_hash, settings_json, created),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        token = _create_session_for_user(conn, row["id"])
    return {"token": token, "user": _public_user_row(row)}


































def save_decision(
    decision: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any]:
    created_at = decision.get("created_at") or now_iso()
    decision_id = decision.get("id") or f"dec_{uuid.uuid4().hex[:10]}"
    decision_type = str(decision["decision_type"])
    tool_calls_value = decision.get("tool_calls", [])
    before_value = decision.get("before_blocks", [])
    after_value = decision.get("after_blocks", [])
    # Silent decisions are ~95% of production traffic. Keep their audit reason
    # and evidence, but do not persist multi-KB tool traces/block snapshots.
    if decision_type in ("SILENT", "NO_CHANGE"):
        if len(json.dumps(tool_calls_value, ensure_ascii=False)) > 2048:
            tool_calls_value = []
        if len(json.dumps(before_value, ensure_ascii=False)) > 2048:
            before_value = []
        if len(json.dumps(after_value, ensure_ascii=False)) > 2048:
            after_value = []
    stored = {
        "id": decision_id,
        "notification_id": decision.get("notification_id", ""),
        "decision_type": decision_type,
        "confidence": float(decision.get("confidence", 0.9)),
        "reason": decision.get("reason", ""),
        "evidence": decision.get("evidence", []),
        "tool_calls": tool_calls_value,
        "route_info": decision.get("route_info"),
        "before_blocks": before_value,
        "after_blocks": after_value,
        "diff_summary": decision.get("diff_summary", ""),
        "reply_draft": decision.get("reply_draft", ""),
        "requires_approval": bool(decision.get("requires_approval", False)),
        "approval_status": decision.get("approval_status", "N/A"),
        "reject_reason": decision.get("reject_reason", ""),
        "trace_file_path": decision.get("trace_file_path", ""),
        "decision_model": decision.get("decision_model")
        if isinstance(decision.get("decision_model"), dict)
        else None,
        "created_at": created_at,
    }
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO decisions (
                id, notification_id, decision_type, confidence, reason,
                evidence_json, tool_calls_json, route_info_json,
                before_blocks_json, after_blocks_json, diff_summary,
                reply_draft, requires_approval, approval_status,
                reject_reason, trace_file_path, decision_model_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                decision_type = excluded.decision_type,
                confidence = excluded.confidence,
                reason = excluded.reason,
                evidence_json = excluded.evidence_json,
                tool_calls_json = excluded.tool_calls_json,
                route_info_json = excluded.route_info_json,
                before_blocks_json = excluded.before_blocks_json,
                after_blocks_json = excluded.after_blocks_json,
                diff_summary = excluded.diff_summary,
                reply_draft = excluded.reply_draft,
                requires_approval = excluded.requires_approval,
                approval_status = excluded.approval_status,
                reject_reason = excluded.reject_reason,
                trace_file_path = excluded.trace_file_path,
                decision_model_json = excluded.decision_model_json
            """,
            (
                stored["id"],
                stored["notification_id"],
                stored["decision_type"],
                stored["confidence"],
                stored["reason"],
                json.dumps(stored["evidence"], ensure_ascii=False),
                json.dumps(stored["tool_calls"], ensure_ascii=False),
                json.dumps(stored["route_info"], ensure_ascii=False)
                if stored["route_info"] is not None
                else None,
                json.dumps(stored["before_blocks"], ensure_ascii=False),
                json.dumps(stored["after_blocks"], ensure_ascii=False),
                stored["diff_summary"],
                stored["reply_draft"],
                1 if stored["requires_approval"] else 0,
                stored["approval_status"],
                stored["reject_reason"],
                stored["trace_file_path"],
                json.dumps(stored["decision_model"], ensure_ascii=False)
                if stored["decision_model"]
                else "{}",
                stored["created_at"],
            ),
        )
    return stored


def get_decision(
    decision_id: str, db_path: Path | None = None
) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM decisions WHERE id = ?", (decision_id,)
        ).fetchone()
    return _row_to_decision(row) if row else None


def get_decisions(
    limit: int = 50, db_path: Path | None = None
) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM decisions ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [_row_to_decision(r) for r in rows]


def update_decision_status(
    decision_id: str,
    approval_status: str,
    reject_reason: str = "",
    trace_file_path: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        if trace_file_path is not None:
            conn.execute(
                """
                UPDATE decisions
                SET approval_status = ?, reject_reason = ?, trace_file_path = ?
                WHERE id = ?
                """,
                (approval_status, reject_reason, trace_file_path, decision_id),
            )
        else:
            conn.execute(
                """
                UPDATE decisions
                SET approval_status = ?, reject_reason = ?
                WHERE id = ?
                """,
                (approval_status, reject_reason, decision_id),
            )
    return get_decision(decision_id, db_path=db_path)


def add_action_history(
    decision_id: str,
    action: str,
    user_feedback: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    record = {
        "id": f"act_{uuid.uuid4().hex[:10]}",
        "decision_id": decision_id,
        "action": action,
        "user_feedback": user_feedback,
        "created_at": now_iso(),
    }
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO action_history (id, decision_id, action, user_feedback, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                record["id"],
                record["decision_id"],
                record["action"],
                record["user_feedback"],
                record["created_at"],
            ),
        )
    return record


def get_action_history(
    limit: int = 30, db_path: Path | None = None
) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM action_history ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [
        {
            "id": r["id"],
            "decision_id": r["decision_id"],
            "action": r["action"],
            "user_feedback": r["user_feedback"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]






















































































def save_chat_message(
    role: str,
    content: str,
    tool_events: list[dict[str, Any]] | None = None,
    attached_decision_id: str | None = None,
    db_path: Path | None = None,
    thought: str = "",
) -> dict[str, Any]:
    record = {
        "id": f"msg_{uuid.uuid4().hex[:10]}",
        "role": role,
        "content": content,
        "tool_events": tool_events or [],
        "attached_decision_id": attached_decision_id,
        "thought": thought or "",
        "created_at": now_iso(),
    }
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO chat_messages (
                id, role, content, tool_events_json, attached_decision_id, thought, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["id"],
                record["role"],
                record["content"],
                json.dumps(record["tool_events"], ensure_ascii=False),
                record["attached_decision_id"],
                record["thought"],
                record["created_at"],
            ),
        )
    return record


def get_chat_messages(
    limit: int = 100, db_path: Path | None = None
) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM chat_messages ORDER BY created_at ASC, rowid ASC LIMIT ?",
            (limit,),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "role": r["role"],
            "content": r["content"],
            "tool_events": json.loads(r["tool_events_json"] or "[]"),
            "attached_decision_id": r["attached_decision_id"],
            "thought": (r["thought"] if "thought" in r.keys() else "") or "",
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def _phone_use_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "goal": row["goal"],
        "source": row["source"],
        "conversation_id": row["conversation_id"],
        "status": row["status"],
        "progress": json.loads(row["progress_json"] or "{}"),
        "result": json.loads(row["result_json"] or "{}"),
        "analysis": row["analysis"],
        "requested_at": row["requested_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "claimed_by": row["claimed_by"],
    }


def create_phone_use_task(
    goal: str,
    source: str = "manual",
    conversation_id: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean = str(goal or "").strip()
    task_id = f"pu_{uuid.uuid4().hex[:12]}"
    now = now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO phone_use_tasks (
                id, goal, source, conversation_id, status, requested_at
            ) VALUES (?, ?, ?, ?, 'PENDING', ?)
            """,
            (task_id, clean, str(source or "manual")[:40], str(conversation_id or "")[:80], now),
        )
        row = conn.execute("SELECT * FROM phone_use_tasks WHERE id = ?", (task_id,)).fetchone()
    return _phone_use_row(row)


def get_phone_use_task(task_id: str, db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM phone_use_tasks WHERE id = ?", (str(task_id or ""),)).fetchone()
    return _phone_use_row(row) if row else None


def get_phone_use_tasks(
    status: str | None = None,
    limit: int = 20,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM phone_use_tasks WHERE status = ? ORDER BY requested_at DESC, rowid DESC LIMIT ?",
                (status, max(1, min(100, int(limit)))),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM phone_use_tasks ORDER BY requested_at DESC, rowid DESC LIMIT ?",
                (max(1, min(100, int(limit))),),
            ).fetchall()
    return [_phone_use_row(r) for r in rows]


def update_phone_use_task(task_id: str, **fields: Any) -> dict[str, Any] | None:
    allowed = {
        "goal",
        "source",
        "conversation_id",
        "status",
        "progress_json",
        "result_json",
        "analysis",
        "started_at",
        "finished_at",
        "claimed_by",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_phone_use_task(task_id)
    for key in ("progress", "result"):
        if key in fields and f"{key}_json" not in updates:
            updates[f"{key}_json"] = json.dumps(fields[key] or {}, ensure_ascii=False)
    columns = ", ".join(f"{key} = ?" for key in updates)
    with get_conn() as conn:
        conn.execute(
            f"UPDATE phone_use_tasks SET {columns} WHERE id = ?",
            (*updates.values(), str(task_id or "")),
        )
        row = conn.execute("SELECT * FROM phone_use_tasks WHERE id = ?", (str(task_id or ""),)).fetchone()
    return _phone_use_row(row) if row else None


def claim_phone_use_task(task_id: str, client_id: str = "android") -> dict[str, Any] | None:
    now = now_iso()
    with get_conn() as conn:
        cursor = conn.execute(
            "UPDATE phone_use_tasks SET status = 'RUNNING', started_at = ?, claimed_by = ? WHERE id = ? AND status = 'PENDING'",
            (now, str(client_id or "android")[:80], str(task_id or "")),
        )
        row = conn.execute("SELECT * FROM phone_use_tasks WHERE id = ?", (str(task_id or ""),)).fetchone()
        if cursor.rowcount == 0:
            return None
    return _phone_use_row(row) if row else None


def _row_to_agent_alert(row: sqlite3.Row) -> dict[str, Any]:
    try:
        meta = json.loads(row["meta_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        meta = {}
    return {
        "id": row["id"],
        "kind": row["kind"],
        "title": row["title"],
        "body": row["body"],
        "decision_id": row["decision_id"],
        "dedupe_key": row["dedupe_key"],
        "meta": meta if isinstance(meta, dict) else {},
        "created_at": row["created_at"],
        "acknowledged": bool(row["acknowledged"]),
    }


def save_agent_alert(
    *,
    kind: str,
    title: str,
    body: str,
    decision_id: str = "",
    dedupe_key: str = "",
    meta: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Persist a proactive alert; a non-empty dedupe_key suppresses repeats."""
    alert_id = f"alrt_{uuid.uuid4().hex[:12]}"
    created = now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO agent_alerts (
                id, kind, title, body, decision_id, dedupe_key, meta_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                alert_id,
                str(kind or "ALERT")[:60],
                str(title or "")[:200],
                str(body or "")[:2000],
                str(decision_id or ""),
                str(dedupe_key or ""),
                json.dumps(meta or {}, ensure_ascii=False),
                created,
            ),
        )
        if dedupe_key:
            row = conn.execute(
                "SELECT * FROM agent_alerts WHERE dedupe_key = ?", (dedupe_key,)
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM agent_alerts WHERE id = ?", (alert_id,)
            ).fetchone()
    assert row is not None
    record = _row_to_agent_alert(row)
    record["duplicate"] = record["id"] != alert_id
    return record


def get_agent_alerts(
    *,
    since: str = "",
    limit: int = 50,
    include_acknowledged: bool = False,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if since:
        clauses.append("created_at >= ?")
        params.append(since)
    if not include_acknowledged:
        clauses.append("acknowledged = 0")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, int(limit)))
    with get_conn(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM agent_alerts {where} ORDER BY created_at DESC, rowid DESC LIMIT ?",
            params,
        ).fetchall()
    alerts = [_row_to_agent_alert(row) for row in rows]
    alerts.reverse()
    return alerts


def acknowledge_agent_alert(
    alert_id: str, db_path: Path | None = None
) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE agent_alerts SET acknowledged = 1 WHERE id = ?",
            (str(alert_id or ""),),
        )
        row = conn.execute(
            "SELECT * FROM agent_alerts WHERE id = ?", (str(alert_id or ""),)
        ).fetchone()
    return _row_to_agent_alert(row) if row else None


def push_token_id(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()[:12]


def upsert_push_token(
    token: str,
    platform: str = "web",
    endpoint: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean = str(token or "").strip()
    if not clean:
        raise ValueError("push token is required")
    now = now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO push_tokens (token, platform, endpoint, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(token) DO UPDATE SET
                platform = excluded.platform,
                endpoint = excluded.endpoint,
                updated_at = excluded.updated_at
            """,
            (clean[:512], str(platform or "web")[:40], str(endpoint or "")[:500], now, now),
        )
        row = conn.execute(
            "SELECT * FROM push_tokens WHERE token = ?", (clean[:512],)
        ).fetchone()
    assert row is not None
    return {
        "id": push_token_id(row["token"]),
        "token": row["token"],
        "platform": row["platform"],
        "endpoint": row["endpoint"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def get_push_tokens(db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM push_tokens ORDER BY updated_at DESC"
        ).fetchall()
    return [
        {
            "id": push_token_id(row["token"]),
            "token": row["token"],
            "platform": row["platform"],
            "endpoint": row["endpoint"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        for row in rows
    ]


def delete_push_token(token: str, db_path: Path | None = None) -> bool:
    with get_conn(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM push_tokens WHERE token = ?", (str(token or "").strip()[:512],)
        )
        return cur.rowcount > 0


def delete_push_token_by_id(token_id: str, db_path: Path | None = None) -> bool:
    clean = str(token_id or "").strip()
    if not clean:
        return False
    for record in get_push_tokens(db_path=db_path):
        if record["id"] == clean:
            return delete_push_token(record["token"], db_path=db_path)
    return False




















































































