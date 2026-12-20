"""Regression tests for the jev-omni live study fixes (offline)."""

from __future__ import annotations

from backend import db, people_graph, routing
from backend.agent import deep_agent, judgments


def test_target_time_prefers_new_time_in_reschedule():
    default = "2026-12-19T19:00:00"
    assert (
        deep_agent._parse_hhmm_from_text(
            "오늘 저녁 7시 약속 8시로 미뤄줘", default
        )[0]
        == "2026-12-19T20:00:00"
    )
    assert (
        deep_agent._parse_hhmm_from_text(
            "오늘 저녁 7시 말고 8시에 보자", default
        )[0]
        == "2026-12-19T20:00:00"
    )
    assert (
        deep_agent._parse_hhmm_from_text("19:30으로 옮겨줘", default)[0]
        == "2026-12-19T19:30:00"
    )


def test_delay_minutes_handles_only_and_korean_style_phrases():
    assert deep_agent._parse_delay_minutes("미안 늦을 것 같아 10분만") == 10
    assert deep_agent._parse_delay_minutes("15분 정도 늦어질 것 같아") == 15
    assert deep_agent._parse_delay_minutes("십분만 늦을게") == 10
    assert deep_agent._parse_delay_minutes("내일 6시에 10분 거리에서 보자") is None


def test_vocative_targeting_someone_else_in_group_is_silent(client):
    judgment = {
        "model": "sionic-ai/jev-omni",
        "intent": "PLAN_INCOMPLETE",
        "intent_probability": 0.82,
        "directed_to_user": 0.8,
        "has_concrete_plan": 0.7,
    }
    kind, info = deep_agent._classify_notification(
        {
            "id": "n_vocative",
            "room_title": "풋살동아리",
            "sender": "민수",
            "text": "영수야 토요일에 터미널에서 보자",
            "timestamp": f"{db.today_str()}T12:00:00",
        },
        [],
        {"notifications": [], "relationship": {"type": "group", "is_group": True}},
        judgment=judgment,
    )
    assert kind == "SILENT"
    assert "영수" in info["reason"]


def test_cancel_without_matching_plan_asks_which_appointment(client):
    today = db.today_str()
    blocks = [
        {
            "id": "blk_other",
            "date": today,
            "title": "수업",
            "start_time": f"{today}T12:00:00",
            "end_time": f"{today}T13:00:00",
            "flexibility": "HARD",
            "location_name": "대학 캠퍼스",
            "status": "CONFIRMED",
            "related_room": "학교",
        }
    ]
    judgment = {
        "model": "sionic-ai/jev-omni",
        "intent": "CHATTER",
        "intent_probability": 0.7,
        "directed_to_user": 0.4,
        "has_concrete_plan": 0.2,
    }
    kind, info = deep_agent._classify_notification(
        {
            "id": "n_cancel",
            "room_title": "인서누나",
            "sender": "인서누나",
            "text": "내일 약속 취소해야 할 것 같아 미안 ㅠㅠ",
            "timestamp": f"{today}T12:00:00",
        },
        blocks,
        {"notifications": []},
        judgment=judgment,
    )
    assert kind == "HOLD"
    assert "어떤 약속" in info["hold_draft"]


def test_area_only_names_are_not_resolved_to_random_businesses():
    assert routing.is_area_only_name("신부동") is True
    assert routing.is_area_only_name("천안시") is True
    assert routing.is_area_only_name("신부동 터미널") is False
    assert routing.is_area_only_name("천안역") is False
    assert routing.resolve_naver_place("신부동") is None


def test_chat_vague_invite_is_not_turned_into_hold(client, monkeypatch):
    monkeypatch.setattr(
        judgments,
        "judge_chat_message",
        lambda *args, **kwargs: {
            "model": "sionic-ai/jev-omni",
            "intent": "PLAN_INCOMPLETE",
            "intent_probability": 0.8,
            "has_concrete_plan": 0.1,
            "directed_to_user": 1.0,
        },
    )
    previous_rows = [
        {"role": "user", "content": "민수랑 내일 6시에 만나기로 했어"},
        {"role": "assistant", "content": "좋아! 그때 보자."},
    ]
    result = deep_agent._chat_appointment_preflight("언제 밥 한번 먹자 ㅋㅋㅋ", previous_rows)
    assert result is None


def test_decision_model_audit_is_persisted(client):
    today = db.today_str()
    saved = db.save_decision(
        {
            "id": "dec_audit_test",
            "notification_id": "n_audit",
            "decision_type": "SILENT",
            "confidence": 0.9,
            "reason": "테스트",
            "evidence": [],
            "tool_calls": [],
            "before_blocks": [],
            "after_blocks": [],
            "diff_summary": "",
            "reply_draft": "",
            "decision_model": {
                "model": "sionic-ai/jev-omni",
                "intent": "CHATTER",
                "intent_probability": 0.91,
                "latency_ms": 120,
            },
            "created_at": f"{today}T12:00:00",
        }
    )
    loaded = db.get_decision(saved["id"])
    assert loaded is not None
    assert loaded["decision_model"]["model"] == "sionic-ai/jev-omni"
    assert loaded["decision_model"]["intent_probability"] == 0.91


def test_human_people_excludes_services():
    people = [
        {"display_name": "쿠팡", "relationship": {"type": "service"}},
        {"display_name": "인서누나", "relationship": {"type": "friend"}},
    ]
    humans = people_graph.human_people(people)
    assert [person["display_name"] for person in humans] == ["인서누나"]
