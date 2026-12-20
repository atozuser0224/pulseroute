from __future__ import annotations

import ast
import sqlite3
from collections import Counter
from pathlib import Path

from backend import db


DAY = "2026-12-17"


def _user_version(db_path: Path) -> int:
    conn = sqlite3.connect(db_path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def test_init_db_is_idempotent_and_records_schema_version(tmp_path: Path):
    db_path = tmp_path / "pulseroute.db"

    db.init_db(db_path)
    first_version = _user_version(db_path)
    with db.get_conn(db_path) as conn:
        first_profiles = conn.execute("SELECT COUNT(*) FROM user_profiles").fetchone()[0]
        first_blocks = conn.execute("SELECT COUNT(*) FROM schedule_blocks").fetchone()[0]

    assert first_version == db.SCHEMA_VERSION >= 1
    assert first_profiles > 0
    assert first_blocks > 0

    db.init_db(db_path)
    assert _user_version(db_path) == first_version
    with db.get_conn(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_profiles").fetchone()[0] == first_profiles
        assert conn.execute("SELECT COUNT(*) FROM schedule_blocks").fetchone()[0] == first_blocks


def test_migrations_upgrade_without_lowering_schema_version(tmp_path: Path):
    db_path = tmp_path / "upgrade.db"
    db.init_db(db_path)
    initial_version = _user_version(db_path)

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA user_version = 0")
        conn.commit()
    finally:
        conn.close()

    db.init_db(db_path)
    upgraded_version = _user_version(db_path)
    assert upgraded_version == db.SCHEMA_VERSION >= initial_version

    db.init_db(db_path)
    assert _user_version(db_path) == upgraded_version


def test_migrations_upgrade_legacy_hook_events_columns(tmp_path: Path):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE hook_events (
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
                processed_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.commit()
    finally:
        conn.close()

    db.init_db(db_path)
    with db.get_conn(db_path) as conn:
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(hook_events)").fetchall()}
        indexes = {str(row[1]) for row in conn.execute("PRAGMA index_list(hook_events)").fetchall()}
    assert {"attempts", "next_attempt_at", "lease_owner"}.issubset(columns)
    assert "idx_hook_events_status" in indexes


def test_file_db_uses_wal_and_busy_timeout(tmp_path: Path):
    db_path = tmp_path / "wal.db"
    db.init_db(db_path)

    with db.get_conn(db_path) as conn:
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        busy_timeout = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])

    assert journal_mode == "wal"
    assert busy_timeout == 5000


def test_user_schedule_plugin_round_trip(tmp_path: Path):
    db_path = tmp_path / "roundtrip.db"
    db.init_db(db_path)

    created = db.create_user("alice", "secret123", "Alice", db_path=db_path)
    token = created["token"]
    user = created["user"]
    assert user["username"] == "alice"
    assert user["display_name"] == "Alice"
    assert "password_hash" not in user
    loaded = db.get_user_by_token(token, db_path=db_path)
    assert loaded is not None
    assert loaded["id"] == user["id"]

    authenticated = db.authenticate_user("alice", "secret123", db_path=db_path)
    assert authenticated is not None
    assert authenticated["user"]["id"] == user["id"]
    assert db.authenticate_user("alice", "wrong-password", db_path=db_path) is None

    block = db.create_schedule_block(
        {
            "id": "blk_roundtrip",
            "date": DAY,
            "title": "테스트 일정",
            "start_time": f"{DAY}T10:00:00",
            "end_time": f"{DAY}T11:00:00",
            "location_name": "천안역",
            "flexibility": "HARD",
        },
        db_path=db_path,
    )
    assert block["id"] == "blk_roundtrip"
    scheduled_ids = {b["id"] for b in db.get_schedule(DAY, db_path=db_path)}
    assert "blk_roundtrip" in scheduled_ids

    updated = db.update_schedule_block(
        "blk_roundtrip",
        {"title": "변경된 일정", "location_name": "신부동 터미널"},
        db_path=db_path,
    )
    assert updated is not None
    assert updated["title"] == "변경된 일정"
    assert updated["location_name"] == "신부동 터미널"

    assert db.delete_schedule_block("blk_roundtrip", db_path=db_path) is True
    assert db.get_schedule_block("blk_roundtrip", db_path=db_path) is None

    assert db.get_installed_plugins(db_path=db_path) == []
    assert db.set_plugin_installed("toss-notif", True, db_path=db_path) == ["toss-notif"]
    assert db.get_installed_plugins(db_path=db_path) == ["toss-notif"]
    assert db.set_plugin_installed("toss-notif", False, db_path=db_path) == []
    assert db.get_installed_plugins(db_path=db_path) == []


def test_db_module_has_no_duplicate_top_level_definitions():
    db_file = Path(__file__).resolve().parent.parent / "backend" / "db.py"
    tree = ast.parse(db_file.read_text(encoding="utf-8"))
    definition_names = [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    assert definition_names
    duplicates = sorted(
        name for name, count in Counter(definition_names).items() if count > 1
    )
    assert duplicates == []
