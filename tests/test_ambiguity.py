from __future__ import annotations

from backend import db
from backend.agent.deep_agent import (
    _find_ambiguous_hour,
    _parse_hhmm_from_text,
    _resolve_ambiguous_hour,
)


def _seed_default_schedule(reset_db) -> None:
    reset_db()
    db.reset_db_from_seed()


def _ingest(client, *, room: str, sender: str, text: str) -> dict:
    response = client.post(
        "/api/notifications/ingest",
        json={
            "package_name": "com.kakao.talk",
            "room_title": room,
            "sender": sender,
            "text": text,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["decision"]


def _block(blocks: list[dict], block_id: str) -> dict:
    match = next(block for block in blocks if block["id"] == block_id)
    return match


def _tool_input(decision: dict, tool_name: str) -> dict:
    for call in reversed(decision.get("tool_calls") or []):
        if call.get("tool") == tool_name:
            return call.get("input") or {}
    raise AssertionError(f"missing tool call: {tool_name}")


def test_find_ambiguous_hour_only_flags_bare_1_to_11_hours():
    assert _find_ambiguous_hour("오늘 7시 정시로 맞춰줘") == 7
    assert _find_ambiguous_hour("3시에 보자") == 3
    assert _find_ambiguous_hour("7:30에 출발하자") == 7
    assert _find_ambiguous_hour("저녁 7시에 보자") is None
    assert _find_ambiguous_hour("오전 7시에 보자") is None
    assert _find_ambiguous_hour("19시에 보자") is None
    assert _find_ambiguous_hour("시간은 나중에 정하자") is None


def test_resolve_ambiguous_hour_uses_target_appointment_time():
    target_19 = {"start_time": "2026-12-17T19:00:00"}
    target_07 = {"start_time": "2026-12-17T07:00:00"}

    assert _resolve_ambiguous_hour(7, target_19, {}) == 19
    assert _resolve_ambiguous_hour(7, target_07, {}) == 7
    assert _resolve_ambiguous_hour(3, target_19, {}) is None


def test_resolve_ambiguous_hour_uses_recent_room_conversation():
    unrelated_target = {"start_time": "2026-12-17T15:00:00"}

    assert (
        _resolve_ambiguous_hour(
            7,
            unrelated_target,
            {"notifications": [{"text": "저녁 7시에 보자"}]},
        )
        == 19
    )
    assert (
        _resolve_ambiguous_hour(
            7,
            unrelated_target,
            {"notifications": [{"text": "오전 7시에 보자"}]},
        )
        == 7
    )
    assert (
        _resolve_ambiguous_hour(
            7,
            unrelated_target,
            {"notifications": [{"text": "시간 맞춰서 보자"}]},
        )
        is None
    )


def test_explicit_meridiem_is_parsed_without_ambiguity():
    default = "2026-12-17T19:00:00"

    assert _parse_hhmm_from_text("저녁 7시에 보자", default)[0] == "2026-12-17T19:00:00"
    assert _parse_hhmm_from_text("오전 7시에 보자", default)[0] == "2026-12-17T07:00:00"


def test_unresolvable_bare_hour_returns_hold(client, reset_db):
    _seed_default_schedule(reset_db)

    decision = _ingest(
        client,
        room="새방",
        sender="지민",
        text="오늘 3시에 신부동 터미널로 바꿀 수 있어?",
    )

    assert decision["decision_type"] == "HOLD"
    assert decision["requires_approval"] is False
    assert decision["before_blocks"] == decision["after_blocks"]
    assert "3시" in decision["reply_draft"]
    assert "오전" in decision["reply_draft"]
    assert "오후" in decision["reply_draft"]
    assert all(
        call["tool"] != "simulate_reschedule"
        for call in decision.get("tool_calls") or []
    )


def test_bare_hour_matching_target_appointment_resolves_to_19(client, reset_db):
    _seed_default_schedule(reset_db)

    decision = _ingest(
        client,
        room="민수",
        sender="민수",
        text="오늘 7시 정시로 맞출 수 있겠어? 신부동 터미널에서 보자",
    )

    assert decision["decision_type"] == "ACTION_PROPOSED"
    assert decision["approval_status"] == "PENDING"
    request = _tool_input(decision, "simulate_reschedule")
    assert request["new_start"][11:] == "19:00:00"
    dinner = _block(decision["after_blocks"], "blk_dinner")
    assert dinner["start_time"][11:13] == "19"
    assert dinner["location_name"] == "신부동 터미널"


def test_explicit_evening_bare_hour_proposes_without_hold(client, reset_db):
    _seed_default_schedule(reset_db)

    decision = _ingest(
        client,
        room="민수",
        sender="민수",
        text="오늘 저녁 7시에 신부동 터미널로 바꿀 수 있어?",
    )

    assert decision["decision_type"] == "ACTION_PROPOSED"
    request = _tool_input(decision, "simulate_reschedule")
    assert request["new_start"][11:] == "19:00:00"
    dinner = _block(decision["after_blocks"], "blk_dinner")
    assert dinner["start_time"][11:13] == "19"


def test_explicit_morning_bare_hour_proposes_without_hold(client, reset_db):
    _seed_default_schedule(reset_db)

    decision = _ingest(
        client,
        room="민수",
        sender="민수",
        text="오늘 오전 7시에 신부동 터미널로 바꿀 수 있어?",
    )

    assert decision["decision_type"] == "ACTION_PROPOSED"
    request = _tool_input(decision, "simulate_reschedule")
    assert request["new_start"][11:] == "07:00:00"
    dinner = _block(decision["after_blocks"], "blk_dinner")
    assert dinner["start_time"][11:13] == "07"
