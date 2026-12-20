"""AI semantic parser tests (offline mocks; live model not called)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from backend import routing
from backend.agent import message_ai


def test_message_ai_normalizes_json_fields(monkeypatch):
    message_ai.clear_cache()
    monkeypatch.setattr(message_ai, "is_enabled", lambda: True)
    monkeypatch.setattr(
        message_ai,
        "_invoke_json",
        lambda system, human: {
            "intent": "new_appointment",
            "directed_to_user": True,
            "date": "2026-12-20",
            "start_time": "6:30",
            "end_time": "",
            "ambiguous_hour": None,
            "meridiem": "pm",
            "duration_minutes": 90,
            "place": "공주대 천안캠",
            "naver_query": "국립공주대학교 천안캠퍼스",
            "delay_minutes": None,
            "target_block_id": "",
            "recurrence": {"kind": "weekly", "count": 4},
            "confidence": 0.93,
        },
    )

    result = message_ai.analyze_message(
        "지언 12/20 6:30 공주대 천안캠",
        today="2026-12-19",
        now="2026-12-19T13:40:00",
    )

    assert result is not None
    assert result["intent"] == "NEW_APPOINTMENT"
    assert result["start_time"] == "06:30"
    assert result["meridiem"] == "PM"
    assert result["duration_minutes"] == 90
    assert result["place"] == "공주대 천안캠"
    assert result["naver_query"] == "국립공주대학교 천안캠퍼스"
    assert result["recurrence"] == {"kind": "weekly", "count": 4}
    assert result["confidence"] == pytest.approx(0.93)


def test_message_ai_filters_untrusted_values(monkeypatch):
    message_ai.clear_cache()
    monkeypatch.setattr(message_ai, "is_enabled", lambda: True)
    monkeypatch.setattr(
        message_ai,
        "_invoke_json",
        lambda system, human: {
            "intent": "SOMETHING_ELSE",
            "date": "tomorrow",
            "start_time": "99:99",
            "ambiguous_hour": 25,
            "meridiem": "noon",
            "duration_minutes": 999,
            "delay_minutes": -3,
            "confidence": 5,
        },
    )

    result = message_ai.analyze_message("아무 메시지", today="2026-12-19")

    assert result is not None
    assert result["intent"] == ""
    assert result["date"] == ""
    assert result["start_time"] == ""
    assert result["ambiguous_hour"] is None
    assert result["meridiem"] == ""
    assert result["duration_minutes"] is None
    assert result["delay_minutes"] is None
    assert result["confidence"] == 1.0


def test_notification_uses_ai_semantic_parse_without_markers(
    client, reset_db, monkeypatch
):
    reset_db()
    campus = {
        "name": "국립공주대학교 천안캠퍼스",
        "address": "충청남도 천안시 서북구 천안대로 1223-24",
        "category": "대학교",
        "lat": 36.8506431,
        "lng": 127.1505068,
        "source": "naver",
    }
    tomorrow = (
        datetime.fromisoformat(db_today()).date() + timedelta(days=1)
    ).isoformat()
    message_ai.clear_cache()
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(
        routing,
        "_fetch_naver_places",
        lambda query, limit: [campus] if "공주대" in query else [],
    )
    monkeypatch.setattr(message_ai, "is_enabled", lambda: True)
    monkeypatch.setattr(
        message_ai,
        "analyze_message",
        lambda text, **kwargs: {
            "intent": "NEW_APPOINTMENT",
            "directed_to_user": True,
            "date": tomorrow,
            "start_time": "18:00",
            "end_time": "",
            "ambiguous_hour": None,
            "meridiem": "",
            "duration_minutes": 60,
            "place": "공주대 천안캠",
            "naver_query": "국립공주대학교 천안캠퍼스",
            "delay_minutes": None,
            "target_block_id": "",
            "recurrence": None,
            "confidence": 0.95,
        },
    )

    response = client.post(
        "/api/notifications/ingest",
        json={
            "package_name": "com.kakao.talk",
            "room_title": "지언",
            "sender": "지언",
            "text": "지언 12/20 18:00 공주대 천안캠",
        },
    )

    assert response.status_code == 200, response.text
    decision = response.json()["decision"]
    assert decision["decision_type"] == "ACTION_PROPOSED", decision
    created = [
        block
        for block in decision.get("after_blocks") or []
        if block.get("date") == tomorrow
        and block.get("flexibility") == "SOFT"
        and block.get("location_name") == "국립공주대학교 천안캠퍼스"
    ]
    assert created
    assert created[0]["start_time"] == f"{tomorrow}T18:00:00"


def test_notification_ai_chatter_stays_silent(client, reset_db, monkeypatch):
    reset_db()
    message_ai.clear_cache()
    monkeypatch.setattr(message_ai, "is_enabled", lambda: True)
    monkeypatch.setattr(
        message_ai,
        "analyze_message",
        lambda text, **kwargs: {
            "intent": "CHATTER",
            "directed_to_user": True,
            "date": "",
            "start_time": "",
            "end_time": "",
            "ambiguous_hour": None,
            "meridiem": "",
            "duration_minutes": 60,
            "place": "",
            "naver_query": "",
            "delay_minutes": None,
            "target_block_id": "",
            "recurrence": None,
            "confidence": 0.8,
        },
    )

    response = client.post(
        "/api/notifications/ingest",
        json={
            "package_name": "com.kakao.talk",
            "room_title": "지언",
            "sender": "지언",
            "text": "ㅋㅋㅋ 이따 연락해",
        },
    )

    assert response.status_code == 200, response.text
    decision = response.json()["decision"]
    assert decision["decision_type"] == "SILENT", decision


def db_today() -> str:
    from backend import db

    return db.today_str()
