from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from backend import calendar_sync, db, external_signals, push, routing
from backend.agent_core import packs
from backend.agent_core.packs import AgentPack
from backend.config import settings


def _scenario_notification(scenario_id: str) -> dict:
    path = Path(__file__).resolve().parent.parent / "data" / "scenarios.json"
    scenarios = json.loads(path.read_text(encoding="utf-8"))
    scenario = next(item for item in scenarios if item["id"] == scenario_id)
    return scenario["notifications"][0]


def _register(client, label: str) -> tuple[dict, dict[str, str]]:
    username = f"{label}_{uuid.uuid4().hex[:8]}"
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pw-1234", "display_name": label},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    return data["user"], {"Authorization": f"Bearer {data['token']}"}


def _set_blocks(user_id: str, blocks: list[dict]) -> None:
    token = db.set_current_user_id(user_id)
    try:
        db.upsert_schedule_blocks(blocks, replace_all=True)
    finally:
        db.reset_current_user_id(token)


def _block(block_id: str, day: str, title: str, start: str, end: str) -> dict:
    return {
        "id": block_id,
        "date": day,
        "title": title,
        "start_time": f"{day}T{start}:00",
        "end_time": f"{day}T{end}:00",
        "flexibility": "HARD",
        "location_name": "천안역",
        "lat": 36.81,
        "lng": 127.15,
        "status": "CONFIRMED",
        "related_room": "",
    }


# --- A: observability -----------------------------------------------------


def test_metrics_endpoint_reports_proposals_hooks_and_alerts(client, reset_db):
    reset_db()
    db.reset_db_from_seed()
    first = client.post(
        "/api/notifications/ingest", json=_scenario_notification("scn_1_reschedule")
    ).json()["decision"]
    assert first["decision_type"] == "ACTION_PROPOSED"
    client.post(f"/api/decisions/{first['id']}/reject", json={"reason": "그대로 갈게"})

    response = client.get("/api/metrics")
    assert response.status_code == 200
    metrics = response.json()["metrics"]
    assert metrics["decisions"]["proposals"]["rejected"] >= 1
    assert metrics["decisions"]["by_type"]["ACTION_PROPOSED"] >= 1
    assert "total_sampled" in metrics["hooks"]
    assert "by_status" in metrics["hooks"]
    assert metrics["alerts"]["unacknowledged"] == 0


# --- B: calendar sync -----------------------------------------------------


def _ics_event(uid: str, day: str, start: str, end: str, title: str, location: str = "천안역") -> str:
    return (
        "BEGIN:VEVENT\n"
        f"UID:{uid}\n"
        f"DTSTART;TZID=Asia/Seoul:{day.replace('-', '')}T{start.replace(':', '')}00\n"
        f"DTEND;TZID=Asia/Seoul:{day.replace('-', '')}T{end.replace(':', '')}00\n"
        f"SUMMARY:{title}\n"
        f"LOCATION:{location}\n"
        "END:VEVENT\n"
    )


def _wrap_ics(*events: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
        + "\r\n".join(events)
        + "END:VCALENDAR\r\n"
    )


def test_calendar_import_is_idempotent_updates_and_deletes(client, reset_db):
    reset_db()
    day = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")
    first_event = _ics_event("uid-a", day, "10:00", "11:00", "치과", "천안역")
    folded_event = _ics_event("uid-b", day, "14:00", "15:00", "팀 회의", "신부동")
    ics = _wrap_ics(first_event, folded_event)

    created = client.post("/api/calendar/import", json={"ics_text": ics}).json()
    assert created["created"] == 2
    assert created["updated"] == 0
    blocks = [b for b in client.get("/api/state").json()["schedule_blocks"] if b["date"] == day]
    imported = {b["title"]: b for b in blocks if str(b.get("related_room", "")).startswith("ICS:")}
    assert set(imported) == {"치과", "팀 회의"}
    assert imported["치과"]["start_time"] == f"{day}T10:00:00"

    again = client.post("/api/calendar/import", json={"ics_text": ics}).json()
    assert again["created"] == 0 and again["updated"] == 0 and again["skipped"] == 2

    changed = client.post(
        "/api/calendar/import",
        json={"ics_text": _wrap_ics(_ics_event("uid-a", day, "10:30", "11:30", "치과 예약"))},
    ).json()
    assert changed["updated"] == 1 and changed["deleted"] == 1
    blocks = [b for b in client.get("/api/state").json()["schedule_blocks"] if b["date"] == day]
    imported = [b for b in blocks if str(b.get("related_room", "")).startswith("ICS:")]
    assert len(imported) == 1
    assert imported[0]["title"] == "치과 예약"
    assert imported[0]["start_time"] == f"{day}T10:30:00"

    exported = client.get("/api/calendar/export.ics")
    assert exported.status_code == 200
    assert "text/calendar" in exported.headers["content-type"]
    assert "BEGIN:VCALENDAR" in exported.text
    assert "SUMMARY:치과 예약" in exported.text


def test_calendar_parser_handles_utc_folded_lines_and_duration():
    day = (datetime.now() + timedelta(days=1)).strftime("%Y%m%d")
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:u1\r\n"
        f"DTSTART:{day}T010000Z\r\n"
        "DURATION:PT1H30M\r\n"
        "SUMMARY:아주 긴 제목이\r\n"
        "  이어지는 경우\r\n"
        "LOCATION:천안\\, 역\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:u2\r\n"
        f"DTSTART;VALUE=DATE:{day}\r\n"
        "SUMMARY:종일 행사\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    parsed = calendar_sync.parse_ics(ics)
    assert len(parsed) == 2
    assert parsed[0]["summary"] == "아주 긴 제목이 이어지는 경우"
    assert parsed[0]["location"] == "천안, 역"
    # 01:00 UTC -> 10:00 KST, duration 90 minutes.
    assert parsed[0]["start_time"].endswith("T10:00:00")
    assert parsed[0]["end_time"].endswith("T11:30:00")
    assert parsed[1]["all_day"] is True


def test_gcal_plugin_endpoint_reuses_calendar_sync(client, reset_db):
    reset_db()
    day = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
    ics = _wrap_ics(_ics_event("g1", day, "09:00", "10:00", "구글 일정"))
    first = client.post("/api/plugins/gcal/sync", json={"ics_text": ics}).json()
    assert first["ok"] is True and first["created"] == 1
    second = client.post("/api/plugins/gcal/sync", json={"ics_text": ics}).json()
    assert second["created"] == 0 and second["skipped"] == 1


# --- B: external signals & push ------------------------------------------


def _upcoming_block(block_id: str, title: str, start_dt: datetime, minutes: int = 60) -> dict:
    end_dt = start_dt + timedelta(minutes=minutes)
    return {
        "id": block_id,
        "date": start_dt.strftime("%Y-%m-%d"),
        "title": title,
        "start_time": start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
        "end_time": end_dt.strftime("%Y-%m-%dT%H:%M:%S"),
        "flexibility": "HARD",
        "location_name": "천안역",
        "lat": 36.81,
        "lng": 127.15,
        "status": "CONFIRMED",
        "related_room": "",
    }


def test_weather_signal_enqueues_and_pack_creates_proactive_alert(client, reset_db):
    reset_db()
    now = datetime.now().replace(microsecond=0)
    _set_blocks(None, [_upcoming_block("blk_weather", "저녁 약속", now + timedelta(hours=1))])

    def fake_weather(_lat: float, _lng: float) -> dict:
        return {
            "current": {"temperature_2m": 18.0, "precipitation": 1.2},
            "hourly": {"precipitation_probability": [80, 70, 20]},
        }

    first = external_signals.refresh_weather_signals(
        now=now, fetcher=fake_weather, force=True
    )
    assert first["enqueued"] is True
    second = external_signals.refresh_weather_signals(
        now=now, fetcher=fake_weather, force=True
    )
    assert second["duplicate"] is True and second["enqueued"] is False

    client.post("/api/automation/tick")
    alerts = client.get("/api/agent-alerts").json()["alerts"]
    weather_alerts = [a for a in alerts if a["kind"] == "WEATHER_ADVISORY"]
    assert len(weather_alerts) == 1
    assert "강수 확률 80%" in weather_alerts[0]["body"]

    proactive = client.get("/api/proactive/alerts?run_tick=false").json()["alerts"]
    assert any(a["id"] == weather_alerts[0]["id"] for a in proactive)

    status = client.get("/api/signals/status").json()
    assert status["last_checked_at"]
    assert status["weather"]["condition"] in {"rain", "temp", "clear"}

    acked = client.post(f"/api/agent-alerts/{weather_alerts[0]['id']}/ack").json()
    assert acked["alert"]["acknowledged"] is True
    assert client.get("/api/agent-alerts").json()["alerts"] == []


def test_transit_signal_detects_route_delay_and_dedupes(client, reset_db, monkeypatch):
    reset_db()
    now = datetime.now().replace(microsecond=0)
    target_start = now + timedelta(hours=2)
    target = _upcoming_block("blk_transit_target", "미팅", target_start)
    travel_start = now + timedelta(hours=1)
    travel_end = travel_start + timedelta(minutes=20)
    travel = {
        "id": "blk_travel_blk_transit_target",
        "date": travel_start.strftime("%Y-%m-%d"),
        "title": "이동: 천안역 → 신부동",
        "start_time": travel_start.strftime("%Y-%m-%dT%H:%M:%S"),
        "end_time": travel_end.strftime("%Y-%m-%dT%H:%M:%S"),
        "flexibility": "TRAVEL",
        "location_name": "천안역 → 신부동",
        "lat": 36.81,
        "lng": 127.15,
        "status": "CONFIRMED",
        "related_room": "",
        "travel_plan": {"origin": "천안역", "destination": "신부동", "duration_minutes": 20},
    }
    _set_blocks(None, [target, travel])

    def slow_route(origin: str, destination: str, mode: str) -> dict:
        return {"duration_minutes": 45, "distance_km": 6.0, "summary": "45분"}

    monkeypatch.setattr(routing, "calculate_naver_route", slow_route)
    first = external_signals.refresh_transit_signals(now=now, force=True, route_fn=slow_route)
    assert first["enqueued"] == 1
    second = external_signals.refresh_transit_signals(now=now, force=True, route_fn=slow_route)
    assert second["enqueued"] == 0

    client.post("/api/automation/tick")
    alerts = [a for a in client.get("/api/agent-alerts").json()["alerts"] if a["kind"] == "TRANSIT_DISRUPTION"]
    assert len(alerts) == 1
    assert "25분" in alerts[0]["body"]
    assert alerts[0]["meta"]["pack_id"] == "transit-watch"


def test_push_token_registration_and_relay_send(client, reset_db, monkeypatch):
    reset_db()
    captured: list[tuple[str, dict]] = []
    monkeypatch.setattr(settings, "PUSH_WEBHOOK_URL", "https://relay.example/push")
    monkeypatch.setattr(push, "_http_post", lambda url, payload: captured.append((url, payload)))

    registered = client.post(
        "/api/push/register",
        json={"token": "device-token-12345678", "platform": "android"},
    )
    assert registered.status_code == 200
    status = client.get("/api/push/status").json()
    assert status["relay_configured"] is True
    assert len(status["tokens"]) == 1
    assert status["tokens"][0]["token"].startswith("devi")
    token_id = status["tokens"][0]["id"]

    sent = client.post("/api/push/test", json={"title": "테스트", "body": "본문"}).json()
    assert sent["ok"] is True and sent["sent"] == 1
    assert captured[0][0] == "https://relay.example/push"
    assert captured[0][1]["token"] == "device-token-12345678"
    assert captured[0][1]["title"] == "테스트"

    removed = client.delete(f"/api/push/register/{token_id}")
    assert removed.status_code == 200 and removed.json()["removed"] is True
    assert client.get("/api/push/status").json()["tokens"] == []

    client.post("/api/push/register", json={"token": "second-token-abcdef", "platform": "web"})
    second = client.get("/api/push/status").json()["tokens"][0]
    legacy = client.delete("/api/push/register", params={"token": "second-token-abcdef"}).json()
    assert legacy["removed"] is True
    assert second["id"]


# --- C: agent packs -------------------------------------------------------


def test_agent_pack_catalog_toggle_and_dispatch(client, reset_db):
    reset_db()
    catalog = client.get("/api/agent-packs").json()["packs"]
    ids = {pack["id"] for pack in catalog}
    assert {"schedule-core", "expense-split", "weather-watch", "transit-watch", "team-coordination"} <= ids

    disabled = client.patch("/api/agent-packs/expense-split", json={"enabled": False}).json()
    assert disabled["pack"]["enabled"] is False
    body = {
        "event_type": "external.expense.expense",
        "payload": {"merchant": "스타벅스", "amount": 10000, "people": 2},
    }
    silent = client.post("/api/agent-packs/expense-split/dispatch", json=body).json()
    assert silent["result"]["ok"] is True
    assert [a for a in client.get("/api/agent-alerts").json()["alerts"] if a["kind"] == "EXPENSE_SPLIT"] == []

    client.patch("/api/agent-packs/expense-split", json={"enabled": True})
    dispatched = client.post(
        "/api/agent-packs/expense-split/dispatch",
        json={**body, "dedupe_key": "test-expense-1"},
    ).json()
    assert dispatched["event"]["status"] in {"DONE", "SKIPPED"}
    alerts = [a for a in client.get("/api/agent-alerts").json()["alerts"] if a["kind"] == "EXPENSE_SPLIT"]
    assert len(alerts) == 1
    assert "5,000원" in alerts[0]["body"]
    assert alerts[0]["meta"]["pack_id"] == "expense-split"

    weather_preset = client.post(
        "/api/agent-packs/weather-watch/dispatch",
        json={
            "event_type": "external.weather.alert",
            "payload": {
                "condition": "rain",
                "severity": "moderate",
                "message": "오후 6시 비 예보가 있어요",
            },
        },
    ).json()
    assert weather_preset["event"]["status"] == "DONE"
    weather_alerts = [
        a for a in client.get("/api/agent-alerts").json()["alerts"] if a["kind"] == "WEATHER_ADVISORY"
    ]
    assert len(weather_alerts) == 1
    assert weather_alerts[0]["body"] == "오후 6시 비 예보가 있어요"

    duplicate = client.post(
        "/api/agent-packs/expense-split/dispatch",
        json={**body, "dedupe_key": "test-expense-1"},
    ).json()
    assert duplicate["event"]["duplicate"] is True
    second = client.post(
        "/api/agent-packs/expense-split/dispatch",
        json={**body, "dedupe_key": "test-expense-2"},
    ).json()
    assert second["ok"] is True
    assert len([a for a in client.get("/api/agent-alerts").json()["alerts"] if a["kind"] == "EXPENSE_SPLIT"]) == 1


def test_custom_pack_registration_dispatches_through_pipeline(client, reset_db):
    reset_db()
    pack_id = f"custom-{uuid.uuid4().hex[:6]}"

    def handler(event_type: str, payload: dict) -> dict:
        text = str(payload.get("text") or "").strip()
        if not text:
            return {"outcome": "SILENT", "reason": "empty"}
        return {
            "outcome": "ALERT",
            "alert": {
                "kind": "PACK_ALERT",
                "title": "커스텀 팩",
                "body": text,
                "dedupe_key": f"{pack_id}:{text}",
            },
        }

    packs.register_pack(
        AgentPack(
            id=pack_id,
            name="Custom",
            domain="custom",
            description="test pack",
            event_prefixes=("external.custom.",),
            actions=("alert",),
            intercept=True,
            handler=handler,
        )
    )
    try:
        response = client.post(
            f"/api/agent-packs/{pack_id}/dispatch",
            json={"event_type": "external.custom.ping", "payload": {"text": "안녕"}},
        )
        assert response.status_code == 200
        alerts = client.get("/api/agent-alerts").json()["alerts"]
        assert any(a["body"] == "안녕" and a["meta"].get("pack_id") == pack_id for a in alerts)
    finally:
        packs.unregister_pack(pack_id)


# --- E: teams -------------------------------------------------------------


def test_team_availability_proposal_conflict_and_confirmation(client, reset_db):
    reset_db()
    user_a, headers_a = _register(client, "민수")
    user_b, headers_b = _register(client, "지언")
    user_c, headers_c = _register(client, "외부인")

    created = client.post("/api/teams", json={"name": "저녁 모임"}, headers=headers_a)
    assert created.status_code == 200, created.text
    team = created.json()["team"]
    team_id = team["id"]
    code = team["invite_code"]
    assert team["member_count"] == 1

    joined = client.post("/api/teams/join", json={"code": code}, headers=headers_b)
    assert joined.status_code == 200, joined.text
    assert joined.json()["team"]["member_count"] == 2

    forbidden = client.get(f"/api/teams/{team_id}", headers=headers_c)
    assert forbidden.status_code == 403

    day = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    _set_blocks(user_a["id"], [_block("blk_a_busy", day, "A 일정", "14:00", "15:00")])
    _set_blocks(user_b["id"], [_block("blk_b_busy", day, "B 일정", "15:00", "16:00")])

    availability = client.get(
        f"/api/teams/{team_id}/availability",
        params={"date_from": day, "date_to": day, "start_hour": 10, "end_hour": 18},
        headers=headers_a,
    )
    assert availability.status_code == 200, availability.text
    data = availability.json()
    slots = {slot["start"]: slot for slot in data["days"][day]["slots"]}
    assert slots["10:00"]["free"] is True
    assert slots["14:00"]["free"] is False and slots["14:00"]["busy_members"] == ["민수"]
    assert slots["15:00"]["free"] is False and slots["15:00"]["busy_members"] == ["지언"]
    common = [(c["start"], c["end"]) for c in data["days"][day]["common_slots"]]
    assert ("10:00", "14:00") in common
    assert ("16:00", "18:00") in common
    # Privacy: no private event titles in availability payload.
    assert "A 일정" not in json.dumps(data, ensure_ascii=False)
    assert "B 일정" not in json.dumps(data, ensure_ascii=False)

    conflict_proposal = client.post(
        f"/api/teams/{team_id}/propose",
        json={
            "title": "겹치는 약속",
            "date": day,
            "start_time": "14:30",
            "end_time": "15:30",
            "location_name": "천안역",
        },
        headers=headers_a,
    ).json()
    assert {c["user_id"] for c in conflict_proposal["conflicts"]} == {user_a["id"], user_b["id"]}
    proposal_id = conflict_proposal["proposal"]["id"]
    blocked = client.post(
        f"/api/teams/{team_id}/proposals/{proposal_id}/confirm",
        json={},
        headers=headers_b,
    )
    assert blocked.status_code == 409
    assert "conflicts" in blocked.json()["detail"]

    confirmed = client.post(
        f"/api/teams/{team_id}/proposals/{proposal_id}/confirm",
        json={"force": True},
        headers=headers_b,
    )
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()
    assert result["proposal"]["status"] == "CONFIRMED"
    assert len(result["blocks"]) == 2

    for uid, headers in ((user_a["id"], headers_a), (user_b["id"], headers_b)):
        token = db.set_current_user_id(uid)
        try:
            blocks = db.get_schedule(date=day)
        finally:
            db.reset_current_user_id(token)
        team_blocks = [b for b in blocks if b.get("related_room") == f"TEAM:{team_id}"]
        assert len(team_blocks) == 1
        assert team_blocks[0]["title"] == "겹치는 약속"
        alerts = client.get("/api/agent-alerts", headers=headers).json()["alerts"]
        assert any(a["kind"] == "TEAM_UPDATE" for a in alerts)

    repeat = client.post(
        f"/api/teams/{team_id}/proposals/{proposal_id}/confirm",
        json={"force": True},
        headers=headers_a,
    )
    assert repeat.status_code == 400

    free_proposal = client.post(
        f"/api/teams/{team_id}/propose",
        json={
            "title": "저녁",
            "date": day,
            "start_time": "10:00",
            "end_time": "11:00",
            "location_name": "신부동",
        },
        headers=headers_a,
    ).json()
    assert free_proposal["conflicts"] == []
    free_confirm = client.post(
        f"/api/teams/{team_id}/proposals/{free_proposal['proposal']['id']}/confirm",
        json={},
        headers=headers_a,
    )
    assert free_confirm.status_code == 200

    left = client.post(f"/api/teams/{team_id}/leave", headers=headers_b).json()
    assert left["ok"] is True and left["deleted"] is False
    assert client.get(f"/api/teams/{team_id}", headers=headers_b).status_code == 403
    teams_a = client.get("/api/teams", headers=headers_a).json()["teams"]
    assert any(t["id"] == team_id and t["member_count"] == 1 for t in teams_a)
