from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from backend import automation, db, hooks_store
from backend.agent_core import events, intervention, runtime, triggers
from backend.agent_core.llm_runner import (
    extract_json_block,
    fill_decision_defaults,
    normalize_live_decision_type,
)
from backend.config import settings


DAY = "2026-12-17"


def _scenario_notification(scenario_id: str) -> dict:
    path = Path(__file__).resolve().parent.parent / "data" / "scenarios.json"
    scenarios = json.loads(path.read_text(encoding="utf-8"))
    scenario = next(item for item in scenarios if item["id"] == scenario_id)
    return scenario["notifications"][0]


def _ingest(client, payload: dict) -> dict:
    response = client.post("/api/notifications/ingest", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["decision"]


def test_trigger_taxonomy_and_event_envelope():
    assert events.trigger_kind("notification.received") == "notification"
    assert events.trigger_kind("location.updated") == "location"
    assert events.trigger_kind("time.adherence_check") == "time"
    assert events.trigger_kind("schedule.changed") == "schedule"
    assert events.trigger_kind("phone.use.request") == "user"
    assert events.trigger_kind("external.hook") == "external"
    assert events.trigger_kind("unknown.event") == "external"

    envelope = events.AgentEvent.from_record(
        {
            "id": "hook_1",
            "event_type": "time.review",
            "source": "time_hook",
            "payload": {"day": DAY},
            "attempts": 2,
        }
    )
    assert envelope.trigger == "time"
    assert envelope.payload == {"day": DAY}
    assert envelope.attempts == 2


def test_collect_time_triggers_separates_detection_from_queue(client, reset_db):
    reset_db()
    db.upsert_schedule_blocks(
        [
            {
                "id": "blk_trigger",
                "date": DAY,
                "title": "약속",
                "start_time": f"{DAY}T12:05:00",
                "end_time": f"{DAY}T13:00:00",
                "flexibility": "SOFT",
                "location_name": "천안역",
                "lat": 36.81,
                "lng": 127.15,
                "status": "CONFIRMED",
                "related_room": "",
            }
        ],
        replace_all=True,
    )
    before = len(hooks_store.list_hook_events(limit=200))

    due = triggers.collect_time_triggers(datetime(2026, 12, 17, 12, 0, 0))

    assert any(
        item["event_type"] == "time.adherence_check"
        and item["payload"]["checkpoint"] == "pre10"
        for item in due
    )
    assert any(item["event_type"] == "time.departure_window" for item in due)
    # Pure detection: no queue rows written until evaluate_time_hooks runs.
    assert len(hooks_store.list_hook_events(limit=200)) == before


def test_hook_queue_retries_with_backoff_then_fails(client, reset_db):
    reset_db()
    now = datetime(2026, 12, 17, 10, 0, 0)
    event = hooks_store.enqueue_hook_event("external.hook", {"x": 1}, source="test")

    first = hooks_store.claim_hook_events(limit=5, owner="w1", now=now)
    assert [e["id"] for e in first] == [event["id"]]
    assert first[0]["attempts"] == 1
    assert first[0]["lease_owner"] == "w1"

    retried = hooks_store.retry_hook_event(
        event["id"], "boom", max_attempts=2, base_seconds=10, now=now
    )
    assert retried["status"] == "PENDING"
    assert retried["next_attempt_at"] == "2026-12-17T10:00:10"
    assert hooks_store.claim_hook_events(limit=5, owner="w2", now=now) == []

    second = hooks_store.claim_hook_events(
        limit=5, owner="w2", now=now + timedelta(seconds=10)
    )
    assert [e["id"] for e in second] == [event["id"]]
    assert second[0]["attempts"] == 2

    failed = hooks_store.retry_hook_event(
        event["id"],
        "boom2",
        max_attempts=2,
        base_seconds=10,
        now=now + timedelta(seconds=10),
    )
    assert failed["status"] == "FAILED"
    assert failed["error"] == "boom2"
    assert hooks_store.claim_hook_events(
        limit=5, owner="w3", now=now + timedelta(seconds=60)
    ) == []


def test_run_cycle_requeues_failed_events_instead_of_dropping(client, reset_db, monkeypatch):
    reset_db()
    db.upsert_schedule_blocks([], replace_all=True)
    event = hooks_store.enqueue_hook_event("external.hook", {"instruction": "x"}, source="test")

    import backend.agent.hook_agent as hook_agent

    def boom(_event):
        raise RuntimeError("agent down")

    monkeypatch.setattr(hook_agent, "run_hook_agent", boom)
    now = datetime(2026, 12, 17, 10, 0, 0)

    result = automation.run_cycle(approve_fn=lambda *a, **k: None, now=now, max_events=5)

    target = next(item for item in result["events"] if item["id"] == event["id"])
    assert target["status"] == "PENDING"
    assert target["error"].startswith("RuntimeError")
    assert target["attempts"] == 1
    assert target["next_attempt_at"] > "2026-12-17T10:00:00"


def test_leader_lease_allows_one_process_and_expires(client, reset_db):
    reset_db()
    now = datetime(2026, 12, 17, 10, 0, 0)

    assert hooks_store.acquire_leader_lease("a", ttl_seconds=30, now=now) is True
    assert hooks_store.acquire_leader_lease("b", ttl_seconds=30, now=now) is False
    assert (
        hooks_store.acquire_leader_lease("a", ttl_seconds=30, now=now + timedelta(seconds=10))
        is True
    )
    # The renewal extends the lease to now+40, so b is still blocked at now+39.
    assert (
        hooks_store.acquire_leader_lease("b", ttl_seconds=30, now=now + timedelta(seconds=39))
        is False
    )
    assert (
        hooks_store.acquire_leader_lease("b", ttl_seconds=30, now=now + timedelta(seconds=41))
        is True
    )
    hooks_store.release_leader_lease("b")
    assert (
        hooks_store.acquire_leader_lease("a", ttl_seconds=30, now=now + timedelta(seconds=42))
        is True
    )


def test_runtime_iteration_only_runs_for_leader(client, reset_db):
    reset_db()
    calls: list[str | None] = []

    def cycle(user_id: str | None) -> dict:
        calls.append(user_id)
        return {"user_id": user_id or "default"}

    first = runtime.run_automation_iteration(cycle, owner="worker-a", ttl_seconds=60)
    assert first["leader"] is True
    assert calls
    count_after_first = len(calls)

    second = runtime.run_automation_iteration(cycle, owner="worker-b", ttl_seconds=60)
    assert second["leader"] is False
    assert len(calls) == count_after_first


def test_rejected_proposal_suppresses_identical_reproposal(client, reset_db):
    reset_db()
    db.reset_db_from_seed()
    payload = _scenario_notification("scn_1_reschedule")

    first = _ingest(client, payload)
    assert first["decision_type"] == "ACTION_PROPOSED"
    reject = client.post(
        f"/api/decisions/{first['id']}/reject", json={"reason": "그대로 갈게"}
    )
    assert reject.status_code == 200, reject.text

    second = _ingest(client, payload)

    assert second["decision_type"] == "SILENT"
    assert second["approval_status"] == "N/A"
    assert second["requires_approval"] is False
    assert any("intervention_suppressed" in str(e) for e in second["evidence"])


def test_unanswered_proposal_expires_as_ignored_and_suppresses_repeat(client, reset_db):
    reset_db()
    db.reset_db_from_seed()
    payload = _scenario_notification("scn_1_reschedule")

    first = _ingest(client, payload)
    assert first["approval_status"] == "PENDING"

    future = datetime.now() + timedelta(hours=settings.INTERVENTION_IGNORE_AFTER_HOURS + 1)
    expired = intervention.expire_ignored_decisions(now=future)

    assert any(
        item["id"] == first["id"] and item["approval_status"] == "IGNORED"
        for item in expired
    )
    history = db.get_action_history(limit=20)
    assert any(
        item["decision_id"] == first["id"] and item["action"] == "IGNORED"
        for item in history
    )

    second = _ingest(client, payload)
    assert second["decision_type"] == "SILENT"
    assert any("previous=IGNORED" in str(e) for e in second["evidence"])


def test_llm_runner_parses_json_and_normalizes_alias():
    parsed = extract_json_block('```json\n{"decision_type": "propose_schedule_patch"}\n```')
    assert parsed is not None
    decision_type = normalize_live_decision_type(parsed.get("decision_type"))
    assert decision_type == "ACTION_PROPOSED"
    filled = fill_decision_defaults(parsed, decision_type)
    assert filled["decision_type"] == "ACTION_PROPOSED"
    assert filled["evidence"] == []
    assert filled["after_blocks"] == []
    assert filled["confidence"] == 0.9
