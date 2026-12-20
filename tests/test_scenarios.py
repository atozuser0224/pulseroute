from __future__ import annotations

import json


def _run(client, scenario_id: str) -> dict:
    response = client.post(f"/api/scenarios/{scenario_id}/run")
    assert response.status_code == 200, response.text
    return response.json()


def _by_id(decision: dict) -> dict[str, dict]:
    return {block["id"]: block for block in decision["after_blocks"]}


def _parse_sse(raw: str) -> list[dict]:
    parsed = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        event = "message"
        data_lines = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            parsed.append({"event": event, "data": json.loads("\n".join(data_lines))})
    return parsed


def test_scenario_01_proposes_venue_change_and_moves_workout(client):
    decision = _run(client, "scn_1_reschedule")["decision"]
    after = _by_id(decision)
    day = after["blk_dinner"]["date"]

    assert decision["decision_type"] == "ACTION_PROPOSED"
    assert after["blk_dinner"]["location_name"] == "신부동 터미널"
    assert after["blk_dinner"]["start_time"] >= f"{day}T19:05:00"
    assert "blk_travel_blk_dinner" in after
    assert after["blk_workout"]["date"] == day
    assert after["blk_workout"]["start_time"] > f"{day}T21:00:00"


def test_scenario_02_silent_noise_needs_no_approval(client):
    decision = _run(client, "scn_2_silent_noise")["decision"]

    assert decision["decision_type"] == "SILENT"
    assert decision["requires_approval"] is False


def test_scenario_03_duplicate_is_no_change(client):
    decision = _run(client, "scn_3_duplicate")["decision"]

    assert decision["decision_type"] == "NO_CHANGE"


def test_scenario_04_missing_details_are_held_with_draft(client):
    decision = _run(client, "scn_4_hold_missing")["decision"]

    assert decision["decision_type"] == "HOLD"
    assert decision["reply_draft"].strip()


def test_scenario_05_rejection_then_personalized_proposal(client):
    decisions = _run(client, "scn_5_reject_and_personalize")["decisions"]
    first, second = decisions
    after = _by_id(second)

    assert first["approval_status"] == "REJECTED"
    assert second["decision_type"] == "ACTION_PROPOSED"
    assert after["blk_dinner"]["start_time"].endswith("19:00:00")
    assert after["blk_workout"]["start_time"].endswith("21:00:00")


def test_chat_sse_has_tool_decision_tokens_and_retrievable_trace(client, reset_db):
    _run(client, "scn_1_reschedule")
    response = client.post("/api/chat/stream", json={"message": "택시로 다시 계산"})
    assert response.status_code == 200, response.text

    events = _parse_sse(response.text)
    event_names = [event["event"] for event in events]
    decisions = [event["data"] for event in events if event["event"] == "decision"]
    assert {"tool_start", "tool_end", "token", "decision", "done"}.issubset(event_names)
    assert decisions
    assert any(
        block["start_time"].endswith("19:00:00")
        for block in decisions[0]["after_blocks"]
    )

    trace_response = client.get(f"/api/traces/{decisions[0]['id']}")
    assert trace_response.status_code == 200
    assert trace_response.json()["decision_id"] == decisions[0]["id"]
