"""Numeric chat-input mode detection and directive parsing tests."""

from __future__ import annotations

import json

from backend import db
from backend.agent import onboarding_ai
from backend.agent.deep_agent import _split_lambda_options
from backend.agent.input_mode import infer_input_type


def _done_payload(sse_text: str) -> dict:
    for block in sse_text.split("\n\n"):
        if "event: done" not in block:
            continue
        for line in block.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    raise AssertionError("done event missing")


def test_infer_input_type_only_for_numeric_questions():
    assert infer_input_type("나이는 몇 살인가요?") == "number"
    assert infer_input_type("학교까지 보통 몇 분 걸려?") == "number"
    assert infer_input_type("학원은 몇 개 다녀?") == "number"
    assert infer_input_type("몇 시에 만날까?") == "text"
    assert infer_input_type("학교는 어디인가요?") == "text"
    assert infer_input_type("나이는 23살이야") == "text"
    assert infer_input_type("") == "text"


def test_split_lambda_options_extracts_input_type_directive():
    text, options, phone_control, input_type = _split_lambda_options(
        "나이는 몇 살인가요?\nOPTIONS: 20대 | 30대\nINPUT_TYPE: number"
    )
    assert text == "나이는 몇 살인가요?"
    assert options == ["20대", "30대"]
    assert phone_control is None
    assert input_type == "number"


def test_onboarding_passes_numeric_input_type(client, reset_db, monkeypatch):
    reset_db()
    start = client.post("/api/onboarding/start", json={})
    assert start.status_code == 200
    assert start.json()["input_type"] == "text"

    def fake_analyze(text, **kwargs):
        return {
            "persona_updates": {"age": "23"},
            "preferred_transport": "",
            "facts": [{"category": "신상", "fact": "나이는 23살이다", "replaces_id": ""}],
            "next_question": "학교까지 보통 몇 분 걸려?",
            "input_type": "number",
            "options": [],
            "done": False,
            "stop": False,
        }

    monkeypatch.setattr(onboarding_ai, "analyze_onboarding_answer", fake_analyze)
    response = client.post("/api/chat/stream", json={"message": "23살"})
    assert response.status_code == 200
    payload = _done_payload(response.text)
    assert payload["input_type"] == "number"
    assert payload["message"]["tool_events"][0]["output"]["input_type"] == "number"
    assert db.get_user_persona()["age"] == "23"
