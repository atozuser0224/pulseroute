"""OpenGateway Decisions integration tests (offline, mocked transport)."""

from __future__ import annotations

from typing import Any

from backend.agent import decision_model, judgments
from backend.agent.decision_model import DecisionResult
from backend.agent.deep_agent import _classify_notification
from backend import db, policy, room_memory
from backend.agent_core import notifications


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.text = ""

    def json(self) -> dict[str, Any]:
        return self._payload


def _enable_decision_model(monkeypatch) -> None:
    monkeypatch.setattr(decision_model, "is_decision_model_enabled", lambda: True)
    monkeypatch.setattr(decision_model.settings, "DECISION_API_KEY", "test-key")
    monkeypatch.setattr(decision_model.settings, "DECISION_BASE_URL", "https://decision.test/v1")
    monkeypatch.setattr(decision_model.settings, "DECISION_MODEL", "sionic-ai/decider-4b")
    monkeypatch.setattr(decision_model.settings, "DECISION_FALLBACK_MODEL", "")
    monkeypatch.setattr(decision_model.settings, "DECISION_TIMEOUT_SECONDS", 2.0)
    decision_model.reset_cache()
    decision_model.reset_stats()


def test_decide_posts_typed_questions_and_parses_answers(monkeypatch):
    _enable_decision_model(monkeypatch)
    captured: dict[str, Any] = {}

    def fake_post(url, *, headers, json, timeout):  # noqa: ARG001
        captured.update({"url": url, "headers": headers, "json": json})
        return _FakeResponse(
            payload={
                "model": "sionic-ai/decider-4b",
                "answers": {
                    "is_plan": {"type": "noul", "noul": 0.91},
                    "intent": {
                        "type": "choice",
                        "choice": "NEW_APPOINTMENT",
                        "probabilities": {"NEW_APPOINTMENT": 0.88, "CHATTER": 0.12},
                        "confidence": 0.8,
                    },
                    "urgency": {"type": "score", "score": 1.4},
                },
                "usage": {"input_tokens": 120, "output_tokens": 0, "total_tokens": 120},
            }
        )

    monkeypatch.setattr(decision_model.httpx, "post", fake_post)
    questions = {
        "is_plan": {"type": "noul", "instructions": "Is this a plan?"},
        "intent": {
            "type": "choice",
            "instructions": "What is the intent?",
            "criteria": {"NEW_APPOINTMENT": "new", "CHATTER": "chat"},
        },
        "urgency": {
            "type": "score",
            "instructions": "How urgent?",
            "criteria": ["low", "high"],
        },
    }
    result = decision_model.decide({"text": "내일 6시에 만나자"}, questions)
    assert result is not None
    assert captured["url"] == "https://decision.test/v1/decisions"
    assert captured["headers"]["Authorization"] == "Bearer test-key"
    assert captured["json"]["model"] == "sionic-ai/decider-4b"
    assert result.choice("intent") == "NEW_APPOINTMENT"
    assert result.choice_probability("intent", "NEW_APPOINTMENT") == 0.88
    assert result.noul("is_plan") == 0.91
    assert result.score("urgency") == 1.4
    assert result.confidence("intent") == 0.8

    # Same payload is served from the short-lived cache.
    cached = decision_model.decide({"text": "내일 6시에 만나자"}, questions)
    assert cached is not None and cached.cached is True
    assert decision_model.stats()["calls"] == 1
    assert decision_model.stats()["cache_hits"] == 1


def test_decide_fails_open_on_http_error(monkeypatch):
    _enable_decision_model(monkeypatch)
    monkeypatch.setattr(
        decision_model.httpx,
        "post",
        lambda *args, **kwargs: _FakeResponse(status_code=503),
    )
    result = decision_model.decide(
        {"text": "hi"}, {"q": {"type": "noul", "instructions": "Is it hi?"}}
    )
    assert result is None
    assert decision_model.stats()["errors"] == 1


def test_judge_notification_normalizes_choice_and_noul(monkeypatch):
    _enable_decision_model(monkeypatch)

    def fake_decide(state, questions, **kwargs):  # noqa: ARG001
        return DecisionResult(
            model="sionic-ai/decider-4b",
            answers={
                "intent": {
                    "type": "choice",
                    "choice": "PLAN_INCOMPLETE",
                    "probabilities": {"PLAN_INCOMPLETE": 0.82, "CHATTER": 0.18},
                    "confidence": 0.7,
                },
                "directed_to_user": {"type": "noul", "noul": 0.88},
                "has_concrete_plan": {"type": "noul", "noul": 0.25},
                "bare_hour": {"type": "noul", "noul": 0.9},
                "meridiem": {
                    "type": "choice",
                    "choice": "PM",
                    "probabilities": {"AM": 0.1, "PM": 0.8, "UNCLEAR": 0.1},
                },
                "needs_user_confirmation": {"type": "noul", "noul": 0.9},
            },
            latency_ms=120,
        )

    monkeypatch.setattr(decision_model, "decide", fake_decide)
    result = judgments.judge_notification(
        {"text": "인서누나랑 6시에 만나기로 했어", "room_title": "인서누나", "sender": "인서누나"},
        recent_messages=[],
        schedule=[],
        today="2026-12-19",
        now="2026-12-19T14:00:00",
    )
    assert result is not None
    assert result["intent"] == "PLAN_INCOMPLETE"
    assert result["intent_probability"] == 0.82
    assert result["directed_to_user"] == 0.88
    assert result["meridiem"] == "PM"
    assert result["meridiem_probability"] == 0.8
    assert result["needs_user_confirmation"] == 0.9
    assert judgments.is_plan_intent(result) is True
    assert judgments.is_silent_intent(result) is False
    assert judgments.meridiem_hint(result)[0] == "PM"


def test_judge_silent_intent_thresholds(monkeypatch):
    _enable_decision_model(monkeypatch)
    monkeypatch.setattr(
        decision_model,
        "decide",
        lambda state, questions, **kwargs: DecisionResult(
            model="sionic-ai/decider-4b",
            answers={
                "intent": {
                    "type": "choice",
                    "choice": "CHATTER",
                    "probabilities": {"CHATTER": 0.91, "NEW_APPOINTMENT": 0.09},
                },
                "directed_to_user": {"type": "noul", "noul": 0.12},
                "has_concrete_plan": {"type": "noul", "noul": 0.05},
                "bare_hour": {"type": "noul", "noul": 0.0},
                "meridiem": {
                    "type": "choice",
                    "choice": "UNCLEAR",
                    "probabilities": {"UNCLEAR": 0.9},
                },
                "needs_user_confirmation": {"type": "noul", "noul": 0.0},
            },
        ),
    )
    result = judgments.judge_notification({"text": "언제 밥 한번 먹자"})
    assert result is not None
    assert judgments.is_silent_intent(result) is True


def test_vague_invite_is_silent_even_if_labelled_plan_incomplete():
    judgment = {
        "intent": "PLAN_INCOMPLETE",
        "intent_probability": 0.58,
        "directed_to_user": 0.11,
        "has_concrete_plan": 0.03,
    }
    assert judgments.is_silent_intent(judgment) is True


def test_chat_judgment_is_never_silent_noise(monkeypatch):
    _enable_decision_model(monkeypatch)
    monkeypatch.setattr(
        decision_model,
        "decide",
        lambda state, questions, **kwargs: DecisionResult(
            model="sionic-ai/jev-omni",
            answers={
                "intent": {
                    "type": "choice",
                    "choice": "NEW_APPOINTMENT",
                    "probabilities": {"NEW_APPOINTMENT": 0.97},
                },
                "bare_hour": {"type": "noul", "noul": 0.0},
                "meridiem": {
                    "type": "choice",
                    "choice": "UNCLEAR",
                    "probabilities": {"UNCLEAR": 1.0},
                },
                "needs_user_confirmation": {"type": "noul", "noul": 0.0},
            },
        ),
    )
    result = judgments.judge_chat_message("인서누나랑 내일 6시에 교보문고에서 만나기로 했어")
    assert result is not None
    assert result["intent"] == "NEW_APPOINTMENT"
    assert result["directed_to_user"] == 1.0
    assert judgments.is_silent_intent(result) is False
    assert judgments.is_plan_intent(result) is True


def test_model_auto_apply_uses_noul_verdict_with_dangerous_veto(monkeypatch):
    monkeypatch.setattr(decision_model, "is_decision_model_enabled", lambda: True)
    monkeypatch.setattr(
        judgments,
        "judge_auto_apply",
        lambda *args, **kwargs: {
            "model": "sionic-ai/decider-4b",
            "safe_to_apply": 0.95,
            "reversible": 0.97,
            "risk": "NEEDS_REVIEW",
            "risk_probability": 0.64,
        },
    )
    allowed, reason = policy._model_auto_apply("notification.received", {})
    assert allowed is True
    assert "decision_model" in reason

    monkeypatch.setattr(
        judgments,
        "judge_auto_apply",
        lambda *args, **kwargs: {
            "model": "sionic-ai/decider-4b",
            "safe_to_apply": 0.95,
            "reversible": 0.97,
            "risk": "DANGEROUS",
            "risk_probability": 0.8,
        },
    )
    allowed, _ = policy._model_auto_apply("notification.received", {})
    assert allowed is False


def test_classify_notification_uses_model_judgment_for_incomplete_plan(client):
    judgment = {
        "model": "sionic-ai/decider-4b",
        "intent": "PLAN_INCOMPLETE",
        "intent_probability": 0.86,
        "directed_to_user": 0.9,
        "has_concrete_plan": 0.2,
        "bare_hour": 0.0,
        "meridiem": "UNCLEAR",
        "meridiem_probability": 0.9,
    }
    notification = {
        "id": "n_model_1",
        "room_title": "인서누나",
        "sender": "인서누나",
        "text": "우리 만나기로 한 거 잊지 않았지?",
        "timestamp": f"{db.today_str()}T12:00:00",
    }
    kind, info = _classify_notification(
        notification, [], {"notifications": []}, judgment=judgment
    )
    assert kind == "NEW_APPOINTMENT"
    assert info["decision_model"]["intent"] == "PLAN_INCOMPLETE"


def test_classify_notification_model_silences_chatter_but_keeps_bare_hour_ambiguity(client):
    chatter = {
        "model": "sionic-ai/decider-4b",
        "intent": "CHATTER",
        "intent_probability": 0.95,
        "directed_to_user": 0.1,
    }
    kind, info = _classify_notification(
        {"id": "n_c", "room_title": "풋살", "sender": "민수", "text": "ㅋㅋㅋ", "timestamp": db.now_iso()},
        [],
        {"notifications": []},
        judgment=chatter,
    )
    assert kind == "SILENT"
    assert "판단 모델" in info["reason"]

    plan = {
        "model": "sionic-ai/decider-4b",
        "intent": "NEW_APPOINTMENT",
        "intent_probability": 0.92,
        "directed_to_user": 0.95,
        "has_concrete_plan": 0.4,
        "bare_hour": 0.9,
        "meridiem": "UNCLEAR",
        "meridiem_probability": 0.4,
    }
    kind, info = _classify_notification(
        {
            "id": "n_plan",
            "room_title": "인서누나",
            "sender": "인서누나",
            "text": "내일 6시에 만나자",
            "timestamp": f"{db.today_str()}T12:00:00",
        },
        [],
        {"notifications": []},
        judgment=plan,
    )
    assert kind == "NEW_APPOINTMENT"
    time_info = info.get("time") or {}
    assert time_info.get("ambiguous_hour") == 6


def test_policy_uses_decision_model_only_inside_hard_invariants(monkeypatch):
    monkeypatch.setattr(decision_model, "is_decision_model_enabled", lambda: True)
    soft_before = [
        {"id": "b1", "date": "2026-12-19", "title": "저녁", "start_time": "2026-12-19T18:00:00", "end_time": "2026-12-19T19:00:00", "flexibility": "SOFT", "location_name": "교보문고 천안점", "status": "CONFIRMED"}
    ]
    soft_after = [{**soft_before[0], "title": "저녁 약속"}]
    hard_before = [{**soft_before[0], "id": "h1", "flexibility": "HARD"}]
    hard_after = [{**hard_before[0], "start_time": "2026-12-19T18:30:00"}]

    monkeypatch.setattr(policy, "_model_auto_apply", lambda event_type, decision: (True, "decision_model(test): SAFE_AUTO"))
    allowed, reason = policy.evaluate_auto_apply(
        "notification.received",
        {"decision_type": "ACTION_PROPOSED", "before_blocks": soft_before, "after_blocks": soft_after, "confidence": 0.9},
    )
    assert allowed is True
    assert "decision_model" in reason

    called = {"n": 0}

    def fail_model(event_type, decision):  # noqa: ARG001
        called["n"] += 1
        return True, "should-not-run"

    monkeypatch.setattr(policy, "_model_auto_apply", fail_model)
    allowed, reason = policy.evaluate_auto_apply(
        "notification.received",
        {"decision_type": "ACTION_PROPOSED", "before_blocks": hard_before, "after_blocks": hard_after, "confidence": 0.9},
    )
    assert allowed is False
    assert "HARD" in reason
    assert called["n"] == 0

    soft_loc_after = [{**soft_before[0], "location_name": "신부동 터미널"}]
    allowed, reason = policy.evaluate_auto_apply(
        "notification.received",
        {"decision_type": "ACTION_PROPOSED", "before_blocks": soft_before, "after_blocks": soft_loc_after, "confidence": 0.99},
    )
    assert allowed is False
    assert "location" in reason
    assert called["n"] == 0

    soft_date_after = [{**soft_before[0], "date": "2026-12-20"}]
    allowed, reason = policy.evaluate_auto_apply(
        "notification.received",
        {"decision_type": "ACTION_PROPOSED", "before_blocks": soft_before, "after_blocks": soft_date_after, "confidence": 0.99},
    )
    assert allowed is False
    assert "date" in reason
    assert called["n"] == 0


def test_room_relationship_uses_decision_model_choice(monkeypatch):
    monkeypatch.setattr(
        judgments,
        "judge_relationship",
        lambda *args, **kwargs: {
            "model": "sionic-ai/decider-4b",
            "type": "family",
            "label": "가족",
            "type_probability": 0.93,
            "is_group": 0.02,
            "closeness": 2.1,
            "intervention": "NORMAL",
        },
    )
    result = room_memory.infer_relationship("인서누나", [], memories=[])
    assert result["type"] == "family"
    assert result["confidence"] == 0.93
    assert any("판단 모델" in reason for reason in result["reasons"])
    assert result["decision_model"]["intervention"] == "NORMAL"


def test_notification_precheck_uses_model_verdict(client, monkeypatch):
    monkeypatch.setattr(
        notifications,
        "_judge_notification_precheck",
        lambda notification: {
            "model": "sionic-ai/decider-4b",
            "intent": "CHATTER",
            "intent_probability": 0.94,
            "directed_to_user": 0.08,
        },
    )
    decision = notifications._precheck_notification(
        {
            "id": "ntf_model_noise",
            "room_title": "풋살",
            "sender": "민수",
            "text": "ㅋㅋㅋㅋ",
            "timestamp": db.now_iso(),
        },
        source="test",
    )
    assert decision is not None
    assert decision["decision_type"] == "SILENT"
    assert "판단 모델" in decision["reason"]

    monkeypatch.setattr(
        notifications,
        "_judge_notification_precheck",
        lambda notification: {
            "model": "sionic-ai/decider-4b",
            "intent": "NEW_APPOINTMENT",
            "intent_probability": 0.92,
            "directed_to_user": 0.95,
        },
    )
    assert notifications._precheck_notification(
        {
            "id": "ntf_model_plan",
            "room_title": "인서누나",
            "sender": "인서누나",
            "text": "내일 6시에 만나자",
            "timestamp": db.now_iso(),
        },
        source="test",
    ) is None


def test_hook_agent_event_ended_uses_model_missed_verdict(client, reset_db, monkeypatch):
    from backend.agent import hook_agent

    today = db.today_str()
    block = {
        "id": "blk_model_end",
        "date": today,
        "title": "저녁 약속",
        "start_time": f"{today}T19:00:00",
        "end_time": f"{today}T20:00:00",
        "flexibility": "SOFT",
        "location_name": "교보문고 천안점",
        "lat": 36.8,
        "lng": 127.15,
        "status": "CONFIRMED",
        "related_room": "",
        "travel_plan": {},
        "updated_at": f"{today}T09:00:00",
    }
    db.upsert_schedule_blocks([block], replace_all=True)
    monkeypatch.setattr(
        judgments,
        "judge_event_ended",
        lambda *args, **kwargs: {
            "model": "sionic-ai/decider-4b",
            "attendance": "MISSED",
            "attendance_probability": 0.93,
            "action": "MARK_COMPLETED",
            "action_probability": 0.8,
        },
    )
    event = {
        "id": "hook_model_missed",
        "event_type": "time.event_ended",
        "source": "time_hook",
        "created_at": f"{today}T20:10:00",
        "payload": {"event_id": "blk_model_end"},
    }
    decision = hook_agent.run_hook_agent(event)
    assert decision["decision_type"] == "HOLD"
    assert "판단 모델" in decision["reason"]
    assert any("미참석" in item for item in decision.get("evidence") or [])


def test_diagnostics_exposes_decision_model_capability(client):
    response = client.get("/api/diagnostics")
    assert response.status_code == 200
    capabilities = response.json()["capabilities"]
    assert capabilities["decision_model"] == "sionic-ai/jev-omni"
    assert "decision_model_live" in capabilities
    assert "decision_model_health" in capabilities
