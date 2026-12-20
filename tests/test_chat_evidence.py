from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from backend import db
from backend.agent import deep_agent


def _done_payload(sse_text: str) -> dict:
    for block in sse_text.split("\n\n"):
        if "event: done" not in block:
            continue
        for line in block.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    raise AssertionError("done event missing")


def test_chat_message_thought_round_trip_and_legacy_column_migration(tmp_path: Path):
    legacy_path = tmp_path / "legacy_chat.db"
    conn = sqlite3.connect(legacy_path)
    try:
        conn.execute(
            """
            CREATE TABLE chat_messages (
                id TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                tool_events_json TEXT NOT NULL DEFAULT '[]',
                attached_decision_id TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()

    db.init_db(legacy_path)
    with db.get_conn(legacy_path) as conn:
        columns = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(chat_messages)").fetchall()
        }
    assert "thought" in columns

    saved = db.save_chat_message(
        role="assistant",
        content="답변이에요.",
        tool_events=[{"tool": "get_current_schedule", "input": {}, "output": {"count": 1}}],
        thought="일정을 먼저 확인했어요.",
        db_path=legacy_path,
    )
    loaded = {m["id"]: m for m in db.get_chat_messages(limit=20, db_path=legacy_path)}
    assert saved["thought"] == "일정을 먼저 확인했어요."
    assert loaded[saved["id"]]["thought"] == "일정을 먼저 확인했어요."
    assert loaded[saved["id"]]["tool_events"][0]["tool"] == "get_current_schedule"


def test_thought_line_is_split_from_chat_text():
    cleaned, thought = deep_agent._extract_thought_line(
        "경로를 계산해봤어요.\n\nTHOUGHT: 이동 시간과 일정 충돌을 먼저 비교했어요."
    )
    assert cleaned == "경로를 계산해봤어요."
    assert thought == "이동 시간과 일정 충돌을 먼저 비교했어요."


def test_chat_stream_persists_evidence_and_thought(client):
    response = client.post("/api/chat/stream", json={"message": "오늘 일정 알려줘"})
    assert response.status_code == 200, response.text
    done = _done_payload(response.text)
    message = done["message"]
    assert message["thought"]
    assert any(
        event.get("tool") == "get_current_schedule"
        for event in message["tool_events"]
    )
    assert done["thought"] == message["thought"]

    state = client.get("/api/state").json()
    stored = next(m for m in state["chat_messages"] if m["id"] == message["id"])
    assert stored["thought"] == message["thought"]
