from __future__ import annotations

import json
from datetime import datetime, timedelta

from backend import db
from backend.agent import appointment_nlu
from backend.agent_core import notifications


def _seed(reset_db) -> str:
    reset_db()
    db.reset_db_from_seed()
    return db.today_str()


def _tomorrow(day: str) -> str:
    return (datetime.fromisoformat(day).date() + timedelta(days=1)).isoformat()


def _ingest(
    client,
    *,
    room: str,
    sender: str,
    text: str,
    timestamp: str,
) -> dict:
    response = client.post(
        "/api/notifications/ingest",
        json={
            "package_name": "com.kakao.talk",
            "room_title": room,
            "sender": sender,
            "text": text,
            "timestamp": timestamp,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["decision"]


def _new_soft_blocks(decision: dict, related_room: str = "") -> list[dict]:
    return [
        block
        for block in decision.get("after_blocks") or []
        if block.get("flexibility") == "SOFT"
        and block.get("status") != "CANCELED"
        and (not related_room or block.get("related_room") == related_room)
    ]


def _parse_sse(raw: str) -> list[dict]:
    events: list[dict] = []
    for chunk in raw.strip().split("\n\n"):
        if not chunk.strip():
            continue
        event = "message"
        data_lines: list[str] = []
        for line in chunk.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append({"event": event, "data": json.loads("\n".join(data_lines))})
    return events


def test_place_answer_completes_pending_appointment(client, reset_db):
    day = _seed(reset_db)
    tomorrow = _tomorrow(day)

    held = _ingest(
        client,
        room="민수",
        sender="민수",
        text="내일 오후 3시에 보자",
        timestamp=f"{day}T10:00:00",
    )
    assert held["decision_type"] == "HOLD"
    assert "어디" in held["reply_draft"] or "장소" in held["reply_draft"]

    answered = _ingest(
        client,
        room="민수",
        sender="민수",
        text="강남역에서",
        timestamp=f"{day}T10:01:00",
    )
    assert answered["decision_type"] == "ACTION_PROPOSED", answered["reason"]
    created = _new_soft_blocks(answered, "민수")
    assert len(created) == 1
    assert created[0]["date"] == tomorrow
    assert created[0]["start_time"] == f"{tomorrow}T15:00:00"
    assert created[0]["location_name"] == "강남역"
    assert any("이어받은 정보" in e for e in answered.get("evidence") or [])


def test_afternoon_answer_then_place_completes_from_hold(client, reset_db):
    day = _seed(reset_db)
    tomorrow = _tomorrow(day)

    first = _ingest(
        client,
        room="인서누나",
        sender="인서누나",
        text="내일 6시에 보자",
        timestamp=f"{day}T13:40:00",
    )
    assert first["decision_type"] == "HOLD"
    assert "6시" in first["reply_draft"]
    assert "오전" in first["reply_draft"] and "오후" in first["reply_draft"]

    second = _ingest(
        client,
        room="인서누나",
        sender="인서누나",
        text="오후야",
        timestamp=f"{day}T13:41:00",
    )
    assert second["decision_type"] == "HOLD", second["reason"]
    assert "어디" in second["reply_draft"] or "장소" in second["reply_draft"]

    third = _ingest(
        client,
        room="인서누나",
        sender="인서누나",
        text="교보문고",
        timestamp=f"{day}T13:42:00",
    )
    assert third["decision_type"] == "ACTION_PROPOSED", third["reason"]
    created = _new_soft_blocks(third, "인서누나")
    assert len(created) == 1
    assert created[0]["date"] == tomorrow
    assert created[0]["start_time"] == f"{tomorrow}T18:00:00"
    assert created[0]["location_name"] == "교보문고"


def test_sequential_missing_date_then_time_then_complete(client, reset_db):
    day = _seed(reset_db)
    tomorrow = _tomorrow(day)

    first = _ingest(
        client,
        room="지민",
        sender="지민",
        text="교보문고에서 보자",
        timestamp=f"{day}T09:00:00",
    )
    assert first["decision_type"] == "HOLD"
    assert "날짜" in first["reply_draft"]

    second = _ingest(
        client,
        room="지민",
        sender="지민",
        text="내일",
        timestamp=f"{day}T09:01:00",
    )
    assert second["decision_type"] == "HOLD", second["reason"]
    assert "시" in second["reply_draft"]

    third = _ingest(
        client,
        room="지민",
        sender="지민",
        text="오후 3시",
        timestamp=f"{day}T09:02:00",
    )
    assert third["decision_type"] == "ACTION_PROPOSED", third["reason"]
    created = _new_soft_blocks(third, "지민")
    assert len(created) == 1
    assert created[0]["date"] == tomorrow
    assert created[0]["start_time"] == f"{tomorrow}T15:00:00"
    assert created[0]["location_name"] == "교보문고"


def test_natural_korean_time_date_and_exit_formats(client, reset_db):
    day = _seed(reset_db)
    next_sat = appointment_nlu.parse_date("담주 토욜", day)
    assert next_sat is not None

    decision = _ingest(
        client,
        room="수진",
        sender="수진",
        text="담주 토욜 저녁 여섯시 반에 스타벅스에서 보자",
        timestamp=f"{day}T13:00:00",
    )
    assert decision["decision_type"] == "ACTION_PROPOSED", decision["reason"]
    created = _new_soft_blocks(decision, "수진")
    assert len(created) == 1
    assert created[0]["date"] == next_sat
    assert created[0]["start_time"] == f"{next_sat}T18:30:00"
    assert created[0]["location_name"] == "스타벅스"

    _seed(reset_db)
    target_day = (datetime.fromisoformat(day).date() + timedelta(days=7))
    exit_decision = _ingest(
        client,
        room="현우",
        sender="현우",
        text=f"{target_day.day}일 저녁 6시 강남역 2번 출구에서 보자",
        timestamp=f"{day}T13:00:00",
    )
    assert exit_decision["decision_type"] == "ACTION_PROPOSED", exit_decision["reason"]
    exit_blocks = _new_soft_blocks(exit_decision, "현우")
    assert len(exit_blocks) == 1
    assert exit_blocks[0]["date"] == target_day.isoformat()
    assert exit_blocks[0]["start_time"] == f"{target_day.isoformat()}T18:00:00"
    assert exit_blocks[0]["location_name"] == "강남역"

    _seed(reset_db)
    relative = _ingest(
        client,
        room="민지",
        sender="민지",
        text="30분 뒤에 강남역에서 보자",
        timestamp=f"{day}T13:00:00",
    )
    assert relative["decision_type"] == "ACTION_PROPOSED", relative["reason"]
    rel_blocks = _new_soft_blocks(relative, "민지")
    assert len(rel_blocks) == 1
    assert rel_blocks[0]["start_time"] == f"{day}T13:30:00"
    assert rel_blocks[0]["location_name"] == "강남역"

    assert appointment_nlu.parse_date("내일모레 보자", day) == _tomorrow(_tomorrow(day))
    assert appointment_nlu.parse_date("글피 보자", day) == (
        datetime.fromisoformat(day).date() + timedelta(days=3)
    ).isoformat()
    assert appointment_nlu.parse_time("여섯시 삼십분에 보자", day)["raw_minute"] == 30
    assert appointment_nlu.extract_place("집에서 보자") == "집"
    assert (
        appointment_nlu.extract_place(
            "야 오늘 7시 저녁 약속 천안역 말고 신부동 터미널 앞 식당으로 바꿀 수 있어?"
        )
        == "신부동 터미널"
    )


def test_prefilter_keeps_short_pending_answers(client, reset_db):
    day = _seed(reset_db)
    assert notifications.classify_notification_noise({"text": "여섯시"}) == ""

    held = _ingest(
        client,
        room="새방",
        sender="새방",
        text="내일 교보문고에서 보자",
        timestamp=f"{day}T10:00:00",
    )
    assert held["decision_type"] == "HOLD"
    assert "시" in held["reply_draft"]

    followup = _ingest(
        client,
        room="새방",
        sender="새방",
        text="여섯시",
        timestamp=f"{day}T10:02:00",
    )
    # Three-character Korean-hour answer must not be eaten by the noise
    # prefilter; it resolves to an AM/PM question (date tomorrow means no
    # afternoon-clock shortcut).
    assert followup["decision_type"] == "HOLD", followup["reason"]
    assert "prefilter" not in " ".join(followup.get("evidence") or [])
    assert "오전" in followup["reply_draft"] and "오후" in followup["reply_draft"]


def test_chat_statement_creates_and_completes_appointment(client, reset_db):
    day = _seed(reset_db)
    tomorrow = _tomorrow(day)

    response = client.post(
        "/api/chat/stream",
        json={
            "message": "인서누나랑 내일 오후 6시에 교보문고에서 만나기로 했어"
        },
    )
    assert response.status_code == 200, response.text
    events = _parse_sse(response.text)
    decisions = [e["data"] for e in events if e["event"] == "decision"]
    assert decisions
    decision = decisions[0]
    assert decision["decision_type"] == "ACTION_PROPOSED"
    assert decision["approval_status"] == "APPROVED"
    created = [
        block
        for block in db.get_schedule()
        if block.get("date") == tomorrow
        and block.get("flexibility") == "SOFT"
        and block.get("location_name") == "교보문고"
    ]
    assert len(created) == 1
    assert created[0]["start_time"] == f"{tomorrow}T18:00:00"
    assert created[0]["related_room"] == "인서누나"
    assert "인서누나" in created[0]["title"]

    _seed(reset_db)
    first = client.post(
        "/api/chat/stream",
        json={"message": "인서누나랑 내일 오후 6시에 만나기로 했어"},
    )
    assert first.status_code == 200
    first_decisions = [
        e["data"] for e in _parse_sse(first.text) if e["event"] == "decision"
    ]
    assert first_decisions and first_decisions[0]["decision_type"] == "HOLD"
    assert "어디" in first_decisions[0]["reply_draft"] or "장소" in first_decisions[0]["reply_draft"]

    second = client.post(
        "/api/chat/stream",
        json={"message": "교보문고에서"},
    )
    assert second.status_code == 200
    second_decisions = [
        e["data"] for e in _parse_sse(second.text) if e["event"] == "decision"
    ]
    assert second_decisions and second_decisions[0]["decision_type"] == "ACTION_PROPOSED"
    created = [
        block
        for block in db.get_schedule()
        if block.get("date") == tomorrow
        and block.get("flexibility") == "SOFT"
        and block.get("location_name") == "교보문고"
    ]
    assert len(created) == 1
    assert created[0]["start_time"] == f"{tomorrow}T18:00:00"
    assert created[0]["related_room"] == "인서누나"


def test_afternoon_answer_completes_complete_context_directly(client, reset_db):
    day = _seed(reset_db)
    tomorrow = _tomorrow(day)

    held = _ingest(
        client,
        room="서연",
        sender="서연",
        text="내일 6시에 강남역에서 보자",
        timestamp=f"{day}T13:40:00",
    )
    assert held["decision_type"] == "HOLD"
    assert "오전" in held["reply_draft"] and "오후" in held["reply_draft"]

    answered = _ingest(
        client,
        room="서연",
        sender="서연",
        text="오후",
        timestamp=f"{day}T13:41:00",
    )
    assert answered["decision_type"] == "ACTION_PROPOSED", answered["reason"]
    created = _new_soft_blocks(answered, "서연")
    assert len(created) == 1
    assert created[0]["date"] == tomorrow
    assert created[0]["start_time"] == f"{tomorrow}T18:00:00"
    assert created[0]["location_name"] == "강남역"


def test_nlu_edge_cases_for_midnight_and_compound_places():
    assert appointment_nlu.parse_time("밤 12시", "2026-12-18")["start"] == "2026-12-18T00:00:00"
    assert appointment_nlu.parse_time("오후 12시", "2026-12-18")["start"] == "2026-12-18T12:00:00"
    assert appointment_nlu.extract_place("학교 앞 카페에서") == "카페"
    assert appointment_nlu.extract_place("천안역 앞 스타벅스에서") == "스타벅스"
    assert appointment_nlu.parse_date("내일모레 보자", "2026-12-18") == "2026-12-20"
    assert appointment_nlu.parse_date("글피 보자", "2026-12-18") == "2026-12-21"


def test_live_llm_silent_cannot_drop_deterministic_appointment(client, reset_db, monkeypatch):
    from backend.agent import deep_agent
    from backend.agent_core.llm_runner import LiveAgentResult

    day = _seed(reset_db)
    db.upsert_schedule_blocks([], replace_all=True)

    monkeypatch.setattr(deep_agent, "is_live_llm_configured", lambda: True)
    monkeypatch.setattr(
        deep_agent,
        "invoke_live_agent",
        lambda **kwargs: LiveAgentResult(
            parsed={
                "decision_type": "SILENT",
                "confidence": 0.4,
                "reason": "live missed it",
                "evidence": [],
                "diff_summary": "",
                "reply_draft": "",
                "route_info": None,
                "before_blocks": [],
                "after_blocks": [],
            },
            decision_type="SILENT",
            raw_decision_type="SILENT",
            tool_calls=[],
        ),
    )

    first = _ingest(
        client,
        room="하늘",
        sender="하늘",
        text="경무야 나 교보문고 더 늦게갈거같애..",
        timestamp=f"{day}T13:38:56",
    )
    assert first["decision_type"] in {"SILENT", "HOLD"}

    decision = _ingest(
        client,
        room="하늘",
        sender="하늘",
        text="한 여섯시?",
        timestamp=f"{day}T13:40:45",
    )
    assert decision["decision_type"] == "ACTION_PROPOSED", decision["reason"]
    created = [
        block
        for block in decision["after_blocks"]
        if block.get("flexibility") == "SOFT"
        and block.get("related_room") == "하늘"
    ]
    assert len(created) == 1
    assert created[0]["date"] == day
    assert created[0]["start_time"] == f"{day}T18:00:00"
    assert created[0]["location_name"] == "교보문고"
    assert "superseded_by_contextual_appointment" in "".join(
        str(call.get("output")) for call in decision.get("tool_calls") or []
    ) or decision["decision_type"] == "ACTION_PROPOSED"


def test_chat_ambiguous_time_followup_across_turns(client, reset_db):
    day = _seed(reset_db)
    tomorrow = _tomorrow(day)

    first = client.post(
        "/api/chat/stream",
        json={"message": "인서누나랑 내일 6시에 만나기로 했어"},
    )
    assert first.status_code == 200
    first_decisions = [
        e["data"] for e in _parse_sse(first.text) if e["event"] == "decision"
    ]
    assert first_decisions and first_decisions[0]["decision_type"] == "HOLD"
    assert "오전" in first_decisions[0]["reply_draft"] and "오후" in first_decisions[0]["reply_draft"]

    second = client.post("/api/chat/stream", json={"message": "오후야"})
    assert second.status_code == 200
    second_decisions = [
        e["data"] for e in _parse_sse(second.text) if e["event"] == "decision"
    ]
    assert second_decisions and second_decisions[0]["decision_type"] == "HOLD"
    second_reply = " ".join(
        str(e.get("data", {}).get("text", ""))
        for e in _parse_sse(second.text)
        if e["event"] == "token"
    )
    assert "어디" in second_reply or "장소" in second_reply

    third = client.post("/api/chat/stream", json={"message": "교보문고에서"})
    assert third.status_code == 200
    third_decisions = [
        e["data"] for e in _parse_sse(third.text) if e["event"] == "decision"
    ]
    assert third_decisions and third_decisions[0]["decision_type"] == "ACTION_PROPOSED"
    assert third_decisions[0]["approval_status"] == "APPROVED"
    created = [
        block
        for block in db.get_schedule()
        if block.get("date") == tomorrow
        and block.get("flexibility") == "SOFT"
        and block.get("location_name") == "교보문고"
    ]
    assert len(created) == 1
    assert created[0]["start_time"] == f"{tomorrow}T18:00:00"
    assert created[0]["related_room"] == "인서누나"
