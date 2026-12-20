from __future__ import annotations

from backend import phone_agent
from backend.schemas import PhoneAgentHistoryEntry, PhoneAgentScreen, PhoneAgentStepRequest


def _result_payload(**overrides):
    payload = {
        "status": "COMPLETED",
        "outcome": "COMPLETED",
        "reply": "엄마에게 도착했다고 보냈어요.",
        "summary": "카카오톡 전송 완료",
        "steps": [{"number": 1, "kind": "open_app", "detail": "카카오톡 실행", "status": "ok"}],
        "plan": [
            {"text": "카카오톡 앱을 연다", "status": "done"},
            {"text": "대화창에 입력한다", "status": "done"},
        ],
    }
    payload.update(overrides)
    return payload


def test_phone_use_task_lifecycle_and_chat_followup(client):
    created = client.post(
        "/api/phone/use/tasks",
        json={"goal": "카카오톡에서 엄마에게 도착했다고 보내기", "source": "automation"},
    )
    assert created.status_code == 200, created.text
    task = created.json()["task"]
    task_id = task["id"]
    assert task["status"] == "PENDING"
    assert task["goal"] == "카카오톡에서 엄마에게 도착했다고 보내기"

    pending = client.get("/api/phone/use/tasks/pending")
    assert pending.status_code == 200, pending.text
    assert any(item["id"] == task_id for item in pending.json()["tasks"])

    started = client.post(f"/api/phone/use/tasks/{task_id}/start")
    assert started.status_code == 200, started.text
    assert started.json()["task"]["status"] == "RUNNING"

    conflict = client.post(f"/api/phone/use/tasks/{task_id}/start")
    assert conflict.status_code == 409

    before_state = client.get("/api/state")
    assert before_state.status_code == 200
    assert task_id in [t["id"] for t in before_state.json()["phone_use_tasks"]]

    finished = client.post(f"/api/phone/use/tasks/{task_id}/result", json=_result_payload())
    assert finished.status_code == 200, finished.text
    body = finished.json()
    assert body["ok"] is True
    assert body["duplicate"] is False
    assert body["task"]["status"] == "COMPLETED"
    assert body["task"]["analysis"]
    message = body["message"]
    assert message["role"] == "assistant"
    assert "카카오톡에서 엄마에게 도착했다고 보내기" in message["content"]
    assert "엄마에게 도착했다고 보냈어요." in message["content"]
    assert "카카오톡 앱을 연다" in message["content"]
    state = body["state"]
    assert any(m["id"] == message["id"] for m in state["chat_messages"])

    duplicate = client.post(f"/api/phone/use/tasks/{task_id}/result", json=_result_payload())
    assert duplicate.status_code == 200, duplicate.text
    duplicate_body = duplicate.json()
    assert duplicate_body["duplicate"] is True
    assert duplicate_body["message"] is None
    after_state = client.get("/api/state").json()
    analysis_messages = [
        m for m in after_state["chat_messages"] if any(
            te.get("tool") == "phone_use" and te.get("input", {}).get("task_id") == task_id
            for te in (m.get("tool_events") or [])
        )
    ]
    assert len(analysis_messages) == 1


def test_phone_use_result_without_task_creates_completed_task_and_analysis(client):
    response = client.post(
        "/api/phone/use/result",
        json={
            "goal": "설정에서 다크 모드 켜기",
            **_result_payload(
                reply="다크 모드를 켰어요.",
                summary="설정 변경 완료",
                plan=[{"text": "설정 앱을 연다", "status": "done"}],
            ),
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["task"]["status"] == "COMPLETED"
    assert body["task"]["goal"] == "설정에서 다크 모드 켜기"
    assert body["duplicate"] is False
    assert "다크 모드를 켰어요." in body["message"]["content"]
    assert any(m["id"] == body["message"]["id"] for m in body["state"]["chat_messages"])


def test_chat_stream_registers_phone_use_task(client):
    response = client.post("/api/chat/stream", json={"message": "크롬 열어줘"})
    assert response.status_code == 200, response.text
    done_payload = None
    for block in response.text.split("\n\n"):
        if "event: done" not in block:
            continue
        for line in block.splitlines():
            if line.startswith("data:"):
                import json

                done_payload = json.loads(line[5:].strip())
    assert done_payload is not None
    task = done_payload.get("phone_use_task")
    assert task and task.get("id")
    assert done_payload.get("phone_control")
    pending = client.get("/api/phone/use/tasks/pending").json()["tasks"]
    assert any(item["id"] == task["id"] for item in pending)


def test_hook_trigger_can_request_phone_use_for_other_features(client):
    response = client.post(
        "/api/hooks/trigger",
        json={
            "event_type": "phone.use.request",
            "payload": {"goal": "알림 설정에서 소리 모드 바꾸기", "source": "automation"},
            "sync": True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["event"]["event_type"] == "phone.use.request"
    pending = client.get("/api/phone/use/tasks/pending").json()["tasks"]
    assert any(
        item["goal"] == "알림 설정에서 소리 모드 바꾸기" and item["source"] == "automation"
        for item in pending
    )


def test_phone_agent_plan_normalization_and_no_history_cap():
    history = [
        PhoneAgentHistoryEntry(step=i, action=f"action {i}", result=f"result {i}", status="ok")
        for i in range(1, 31)
    ]
    req = PhoneAgentStepRequest(
        goal="카카오톡에서 엄마에게 메시지 보내기",
        step=250,
        max_steps=0,
        screen=PhoneAgentScreen(width=100, height=100, screen_width=1080, screen_height=2400),
        history=history,
        plan=["카카오톡 앱을 연다", "대화창에 입력한다"],
        completed=["카카오톡 앱을 연다"],
    )
    assert req.step == 250
    assert req.max_steps == 0
    text = phone_agent._history_text(req)
    assert "step 1:" in text
    assert "step 30:" in text
    assert "(없음)" not in text

    plan = phone_agent._normalize_plan(
        {
            "thought": "다음 단계",
            "goal": "카카오톡으로 도착 알림 보내기",
            "plan": ["카카오톡 앱을 연다", "대화창에 입력한다", "전송한다"],
            "sentence": "대화창에 입력한다",
            "sentence_done": True,
            "completed": ["카카오톡 앱을 연다"],
            "status": "입력 중",
            "reply": "",
            "done": False,
            "actions": [{"type": "type", "text": "도착했어"}],
        },
        req,
    )
    assert plan["goal"] == "카카오톡으로 도착 알림 보내기"
    assert plan["plan"] == ["카카오톡 앱을 연다", "대화창에 입력한다", "전송한다"]
    assert plan["sentence"] == "대화창에 입력한다"
    assert plan["sentence_done"] is True
    assert "카카오톡 앱을 연다" in plan["completed"]
    assert plan["actions"][0]["type"] == "type"

    fallback = phone_agent._normalize_plan(
        {
            "done": True,
            "reply": "끝",
            "status": "완료",
            "actions": [],
            "sentence": "전송한다",
            "completed": ["카카오톡 앱을 연다", "대화창에 입력한다"],
        },
        req,
    )
    assert fallback["goal"] == "카카오톡에서 엄마에게 메시지 보내기"
    assert fallback["plan"] == ["카카오톡 앱을 연다", "대화창에 입력한다", "전송한다"]
    assert fallback["done"] is True
