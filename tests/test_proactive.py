from __future__ import annotations

from datetime import datetime, timedelta


OLD_SINCE = "2020-01-01T00:00:00"


def _run_scenario(client, scenario_id: str) -> dict:
    response = client.post(f"/api/scenarios/{scenario_id}/run")
    assert response.status_code == 200, response.text
    return response.json()


def _alerts(client, **params) -> dict:
    response = client.get("/api/proactive/alerts", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_proactive_alerts_without_tick_returns_shape(client):
    payload = _alerts(client, run_tick="0")

    assert payload["ok"] is True
    assert isinstance(payload["cursor"], str) and payload["cursor"]
    assert isinstance(payload["alerts"], list)
    assert isinstance(payload["processed"], int)


def test_pending_decision_appears_as_action_proposed(client):
    decision = _run_scenario(client, "scn_1_reschedule")["decision"]
    assert decision["approval_status"] == "PENDING"

    payload = _alerts(client, run_tick="0", since=OLD_SINCE)

    matching = [a for a in payload["alerts"] if a["decision_id"] == decision["id"]]
    assert len(matching) == 1
    item = matching[0]
    assert item["id"] == decision["id"]
    assert item["kind"] == "ACTION_PROPOSED"
    assert item["decision_type"] == "ACTION_PROPOSED"
    assert item["title"] == "일정 변경 제안"
    assert item["body"] == (decision["diff_summary"] or decision["reason"])
    assert item["body"]
    assert item["reply_draft"] == decision["reply_draft"]
    assert item["created_at"] == decision["created_at"]
    assert set(item) == {
        "id",
        "kind",
        "decision_id",
        "decision_type",
        "title",
        "body",
        "reply_draft",
        "created_at",
    }


def test_approved_decision_appears_as_auto_applied_and_drops_pending(client):
    decision = _run_scenario(client, "scn_1_reschedule")["decision"]
    before_approve = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    approve_response = client.post(f"/api/decisions/{decision['id']}/approve")
    assert approve_response.status_code == 200, approve_response.text

    payload = _alerts(client, run_tick="0", since=before_approve)

    matching = [a for a in payload["alerts"] if a["decision_id"] == decision["id"]]
    assert len(matching) == 1
    item = matching[0]
    assert item["kind"] == "AUTO_APPLIED"
    assert item["id"] == decision["id"]
    assert item["decision_type"] == "ACTION_PROPOSED"
    assert item["title"] == "자동 반영됨 · 되돌리기 가능"
    assert item["body"] == (decision["diff_summary"] or decision["reason"])
    assert item["reply_draft"] == ""
    assert item["created_at"]


def test_since_filters_out_older_decisions(client):
    decision = _run_scenario(client, "scn_1_reschedule")["decision"]
    created_at = datetime.fromisoformat(decision["created_at"])
    after_created = (created_at + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S")

    payload = _alerts(client, run_tick="0", since=after_created)

    assert all(a["decision_id"] != decision["id"] for a in payload["alerts"])


def test_proactive_alerts_with_tick_runs_processing(client):
    payload = _alerts(client, run_tick="1")
    assert payload["ok"] is True
    assert isinstance(payload["cursor"], str) and payload["cursor"]
    assert isinstance(payload["processed"], int)
    assert isinstance(payload["alerts"], list)
    for item in payload["alerts"]:
        assert set(item) == {
            "id",
            "kind",
            "decision_id",
            "decision_type",
            "title",
            "body",
            "reply_draft",
            "created_at",
        }
