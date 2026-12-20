from __future__ import annotations

import time
from datetime import datetime, timedelta

from backend import db, hooks_store, tracer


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


def test_version_diagnostics_and_readiness_endpoints(client):
    version = client.get("/api/version")
    assert version.status_code == 200
    payload = version.json()
    assert payload["ok"] is True
    assert payload["version"]
    assert "frontend/app.js" in payload["files"]

    ready = client.get("/api/health/ready")
    assert ready.status_code == 200
    ready_body = ready.json()
    assert ready_body["ok"] is True
    assert ready_body["db_ready"] is True
    assert isinstance(ready_body["schema_version"], int)

    diagnostics = client.get("/api/diagnostics")
    assert diagnostics.status_code == 200
    diag = diagnostics.json()
    assert diag["db"]["decisions_total"] == 0
    assert "automation" in diag and "device" in diag and "storage" in diag


def test_route_without_upcoming_appointment_returns_benign_empty_payload(client):
    response = client.get("/api/route", params={"origin": "current"})
    assert response.status_code == 200
    body = response.json()
    assert body["route"] is None
    assert body["reason"] == "no_upcoming"


def test_noise_and_exact_duplicate_notifications_are_silent_without_llm(client):
    first = _ingest(client, room="친구방", sender="철수", text="ㅋㅋㅋ")
    assert first["decision_type"] == "SILENT"
    assert "prefilter" in " ".join(first.get("evidence") or [])

    second = _ingest(client, room="친구방", sender="철수", text="ㅋㅋㅋ")
    assert second["decision_type"] == "SILENT"
    assert "중복" in second["reason"]


def test_duplicate_pending_hold_in_same_room_is_suppressed(client, reset_db):
    reset_db()
    db.reset_db_from_seed()
    first = _ingest(client, room="민수", sender="민수", text="내일 오후 3시에 보자")
    assert first["decision_type"] == "HOLD"

    second = _ingest(client, room="민수", sender="민수", text="모레 오후 4시에 보자")
    assert second["decision_type"] == "SILENT"
    assert second.get("original_decision_type") == "HOLD"
    assert second["approval_status"] == "IGNORED"


def test_automation_last_error_is_cleared_after_successful_cycle(client):
    hooks_store.update_automation_config({"last_error": "ImportError: stale"})
    response = client.post("/api/automation/tick")
    assert response.status_code == 200
    config = hooks_store.get_automation_config()
    assert config["last_error"] == ""
    assert config["last_success_at"]


def test_app_logs_redact_tokens_and_rotate(client, test_data_dir, monkeypatch):
    from backend import main as main_module

    token_message = "GET /api/events?token=super-secret-value&x=1 failed"
    logged = client.post("/api/app-logs", json={"message": token_message, "tag": "WebViewError"})
    assert logged.status_code == 200
    logs = client.get("/api/app-logs").json()["logs"]
    assert logs[-1]["message"].endswith("token=***&x=1 failed")

    monkeypatch.setattr(main_module, "_APP_LOG_MAX_BYTES", 200)
    for index in range(4):
        client.post(
            "/api/app-logs",
            json={"message": f"rotation test {index} " + ("x" * 150), "tag": "Rotate"},
        )
    log_path = db.get_user_data_dir() / "app_logs.jsonl"
    backup = log_path.with_name(log_path.name + ".1")
    assert backup.exists()


def test_silent_decisions_are_slimmed_and_old_ones_pruned(client, reset_db, test_data_dir):
    reset_db()
    big_tool_calls = [{"tool": "x", "args": {"blob": "y" * 4000}}]
    saved = db.save_decision(
        {
            "decision_type": "SILENT",
            "reason": "noise",
            "tool_calls": big_tool_calls,
        }
    )
    loaded = db.get_decision(saved["id"])
    assert loaded is not None
    assert loaded["tool_calls"] == []

    old_id = "dec_old_silent"
    old_created = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
    with db.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO decisions (
                id, notification_id, decision_type, confidence, reason,
                evidence_json, tool_calls_json, route_info_json,
                before_blocks_json, after_blocks_json, diff_summary,
                reply_draft, requires_approval, approval_status,
                reject_reason, trace_file_path, created_at
            ) VALUES (?, '', 'SILENT', 0.9, 'old', '[]', '[]', NULL,
                      '[]', '[]', '', '', 0, 'N/A', '', '', ?)
            """,
            (old_id, old_created),
        )
    result = db.run_maintenance(retention_days=14)
    assert result["deleted_decisions"] >= 1
    assert db.get_decision(old_id) is None


def test_silent_traces_are_skipped_by_default(monkeypatch):
    monkeypatch.delenv("TRACE_INCLUDE_SILENT", raising=False)
    path = tracer.save_trace(
        "dec_test",
        None,
        None,
        [],
        {"decision_type": "SILENT", "reason": "quiet"},
    )
    assert path == ""


def test_call_upload_runs_as_background_job(client, monkeypatch):
    from backend import main as main_module

    async def fake_transcribe(raw_bytes, filename, mime_type):
        return "오늘 저녁 7시에 신부동 터미널에서 만나자", []

    monkeypatch.setattr(main_module, "_transcribe_call_audio", fake_transcribe)
    response = client.post(
        "/api/plugins/call/upload",
        data={"caller": "민수", "duration_sec": "12"},
        files={"file": ("call_test.m4a", b"fake-audio-bytes", "audio/mp4")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["pending"] is True
    job_id = body["job_id"]

    job = None
    for _ in range(100):
        poll = client.get(f"/api/plugins/call/jobs/{job_id}")
        assert poll.status_code == 200
        job = poll.json()
        if job["status"] in {"DONE", "ERROR"}:
            break
        time.sleep(0.05)
    assert job is not None and job["status"] == "DONE", job
    assert job["result"]["transcript"]["transcript_text"].startswith("오늘 저녁 7시")
