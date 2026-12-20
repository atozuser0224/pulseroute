"""Adaptive conversational onboarding regression tests."""

from __future__ import annotations

import json

import pytest

from backend import db
from backend.agent import onboarding, onboarding_ai


@pytest.fixture(autouse=True)
def _clean_memories(client):
    def clear() -> None:
        for memory in db.get_user_memories(limit=500):
            db.delete_user_memory(memory["id"])

    clear()
    yield
    clear()


def _done_payload(sse_text: str) -> dict:
    for block in sse_text.split("\n\n"):
        if "event: done" not in block:
            continue
        for line in block.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    raise AssertionError("done event missing")


def _chat(client, message: str) -> dict:
    response = client.post("/api/chat/stream", json={"message": message})
    assert response.status_code == 200, response.text
    return _done_payload(response.text)


def test_onboarding_start_is_single_question_and_idempotent(client, reset_db):
    reset_db()

    status = client.get("/api/onboarding/status")
    assert status.status_code == 200
    ob = status.json()["onboarding"]
    assert ob["needed"] is True
    assert ob["started"] is False
    assert ob["next_field"] == "adaptive"

    first = client.post("/api/onboarding/start", json={})
    assert first.status_code == 200
    body = first.json()
    assert body["started"] is True
    assert body["created"] is True
    question = body["message"]["content"]
    assert "뭐라고 불러" in question
    assert question.count("?") == 1

    assistant_count = len(
        [m for m in db.get_chat_messages(limit=100) if m["role"] == "assistant"]
    )
    second = client.post("/api/onboarding/start", json={})
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert (
        len([m for m in db.get_chat_messages(limit=100) if m["role"] == "assistant"])
        == assistant_count
    )


def test_adaptive_onboarding_chains_followups_and_saves_many_facts(client, reset_db, monkeypatch):
    reset_db()
    client.post("/api/onboarding/start", json={}).raise_for_status()

    def fake_analyze(text, **kwargs):
        if text == "현준":
            return {
                "persona_updates": {"name": "현준"},
                "preferred_transport": "",
                "facts": [{"category": "신상", "fact": "이름은 현준이다", "replaces_id": ""}],
                "next_question": "학교는 어디 다녀? 캠퍼스랑 전공도 알려줘",
                "options": ["공주대 천안캠", "다른 학교"],
                "done": False,
                "stop": False,
            }
        if text == "공주대 천안캠 컴공 2학년":
            return {
                "persona_updates": {
                    "school": "국립공주대학교 천안캠퍼스",
                    "major": "컴퓨터공학",
                },
                "preferred_transport": "TRANSIT",
                "facts": [
                    {"category": "신상", "fact": "국립공주대학교 천안캠퍼스에 다닌다", "replaces_id": ""},
                    {"category": "신상", "fact": "컴퓨터공학과 2학년이다", "replaces_id": ""},
                    {"category": "선호", "fact": "주로 대중교통을 이용한다", "replaces_id": ""},
                ],
                "next_question": "그럼 학교는 보통 어떻게 오가?",
                "options": ["버스", "택시"],
                "done": False,
                "stop": False,
            }
        raise AssertionError(f"unexpected answer: {text}")

    monkeypatch.setattr(onboarding_ai, "analyze_onboarding_answer", fake_analyze)

    first = _chat(client, "현준")
    persona = db.get_user_persona()
    assert persona["name"] == "현준"
    assert "학교는 어디 다녀?" in first["message"]["content"]
    assert first["options"] == ["공주대 천안캠", "다른 학교", "그만하기"]
    assert "근거" not in first["message"]["content"]

    second = _chat(client, "공주대 천안캠 컴공 2학년")
    persona = db.get_user_persona()
    assert persona["school"] == "국립공주대학교 천안캠퍼스"
    assert persona["major"] == "컴퓨터공학"
    assert "어떻게 오가" in second["message"]["content"]
    assert second["options"] == ["버스", "택시", "그만하기"]
    memories = db.get_user_memories(limit=50)
    assert len(memories) == 4
    assert any("대중교통" in m["fact"] for m in memories)
    active = next(p for p in db.get_profiles() if p["is_active"])
    assert active["preferred_transport"] == "TRANSIT"

    # Repeated start calls must not duplicate the current follow-up question.
    repeated = client.post("/api/onboarding/start", json={})
    assert repeated.status_code == 200
    assert repeated.json()["created"] is False


def test_onboarding_completes_after_collecting_target_facts(client, reset_db, monkeypatch):
    reset_db()
    for index in range(onboarding.TARGET_FACTS - 1):
        db.upsert_user_memory(category="기타", fact=f"기존 사실 {index}", source="test")
    client.post("/api/onboarding/start", json={}).raise_for_status()

    def fake_analyze(text, **kwargs):
        return {
            "persona_updates": {"name": "현준"},
            "preferred_transport": "",
            "facts": [
                {"category": "신상", "fact": "이름은 현준이다", "replaces_id": ""},
                {"category": "선호", "fact": "저녁 약속을 좋아한다", "replaces_id": ""},
            ],
            "next_question": "더 물어볼 질문",
            "options": [],
            "done": False,
            "stop": False,
        }

    monkeypatch.setattr(onboarding_ai, "analyze_onboarding_answer", fake_analyze)

    result = _chat(client, "현준이고 저녁 약속 좋아해")
    persona = db.get_user_persona()
    assert persona["onboarding_done"] == "1"
    assert persona["onboarding_started"] == "0"
    assert "기억을 쌓았어요" in result["message"]["content"]
    assert result["message"]["tool_events"][0]["tool"] == "onboarding"
    assert result["message"]["tool_events"][0]["output"]["done"] is True
    assert client.get("/api/state").json()["onboarding"]["done"] is True

    # After onboarding, normal chat must resume instead of being intercepted.
    normal = _chat(client, "오늘 일정 알려줘")
    assert "일정" in normal["message"]["content"]


def test_onboarding_stop_on_skip_every_time(client, reset_db):
    reset_db()
    client.post("/api/onboarding/start", json={}).raise_for_status()

    stop = _chat(client, "나중에 할게요")
    persona = db.get_user_persona()
    assert persona["onboarding_done"] == "1"
    assert persona["onboarding_started"] == "0"
    assert "나중에" in stop["message"]["content"]
    assert client.get("/api/state").json()["onboarding"]["done"] is True


def test_onboarding_stops_after_max_six_turns(client, reset_db, monkeypatch):
    reset_db()
    client.post("/api/onboarding/start", json={}).raise_for_status()

    def fake_analyze(text, **kwargs):
        return {
            "persona_updates": {},
            "preferred_transport": "",
            "facts": [{"category": "기타", "fact": f"사실 {text}", "replaces_id": ""}],
            "next_question": "다음 질문은?",
            "options": [],
            "done": False,
            "stop": False,
        }

    monkeypatch.setattr(onboarding_ai, "analyze_onboarding_answer", fake_analyze)

    for index in range(onboarding.MAX_TURNS - 1):
        result = _chat(client, f"답변 {index}")
        assert result["message"]["tool_events"][0]["output"]["done"] is False
    last = _chat(client, "마지막 답변")
    assert last["message"]["tool_events"][0]["output"]["done"] is True
    assert db.get_user_persona()["onboarding_done"] == "1"
    assert client.get("/api/state").json()["onboarding"]["done"] is True


def test_onboarding_quick_stop_chip_works_without_model(client, reset_db, monkeypatch):
    reset_db()
    client.post("/api/onboarding/start", json={}).raise_for_status()

    def boom(*args, **kwargs):
        raise AssertionError("model should not be called for stop request")

    monkeypatch.setattr(onboarding_ai, "analyze_onboarding_answer", boom)
    result = _chat(client, "그만하기")
    assert db.get_user_persona()["onboarding_done"] == "1"
    assert "여기까지" in result["message"]["content"]


def test_onboarding_fallback_without_model_still_chains_and_collects(client, reset_db):
    reset_db()
    client.post("/api/onboarding/start", json={}).raise_for_status()

    first = _chat(client, "현준")
    persona = db.get_user_persona()
    assert persona["name"] == "현준"
    assert persona["onboarding_done"] != "1"
    assert "다음" not in first["message"]["content"]
    assert "?" in first["message"]["content"]
    assert len(db.get_user_memories(limit=50)) >= 1

    second = _chat(client, "학교는 공주대 다녀")
    assert second["message"]["content"].count("?") == 1
    assert len(db.get_user_memories(limit=50)) >= 2
