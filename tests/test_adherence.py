from __future__ import annotations

import json
from datetime import datetime, timedelta

from backend import adherence, automation, db, hooks_store, policy, routing


DAY = "2026-12-17"
STATION = routing.LOCATIONS["천안역"]
HOME = routing.LOCATIONS["집 앞 헬스장"]
PROFILE = {"preferred_transport": "TRANSIT", "buffer_minutes": 20}


def _block(
    block_id: str = "blk_event",
    *,
    flexibility: str = "SOFT",
    title: str = "저녁 약속",
    start: str = "19:00",
    end: str = "20:00",
    location: str = "천안역",
    lat: float | None = STATION[0],
    lng: float | None = STATION[1],
    status: str = "CONFIRMED",
    date: str = DAY,
) -> dict:
    return {
        "id": block_id,
        "date": date,
        "title": title,
        "start_time": f"{date}T{start}:00",
        "end_time": f"{date}T{end}:00",
        "flexibility": flexibility,
        "location_name": location,
        "lat": 0.0 if lat is None else float(lat),
        "lng": 0.0 if lng is None else float(lng),
        "status": status,
        "related_room": "",
        "travel_plan": {},
        "updated_at": f"{date}T09:00:00",
    }


def _location(
    label: str = "집",
    *,
    now: datetime,
    minutes_ago: float = 5.0,
    updated_at: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
) -> dict:
    if lat is None or lng is None:
        coord = routing.get_location_coord(label)
        if coord is None:
            coord = HOME if label == "집" else STATION
        lat, lng = coord
    stamp = updated_at or (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"lat": float(lat), "lng": float(lng), "label": label, "updated_at": stamp}


def _set_device_location(lat: float, lng: float, label: str, updated_at: str) -> None:
    db.set_device_location(lat=lat, lng=lng, accuracy=10, label=label)
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT value FROM device_state WHERE key = 'user_location'"
        ).fetchone()
        assert row is not None
        record = json.loads(row["value"])
        record["updated_at"] = updated_at
        conn.execute(
            "UPDATE device_state SET value = ?, updated_at = ? WHERE key = 'user_location'",
            (json.dumps(record, ensure_ascii=False), updated_at),
        )


# ---------------------------------------------------------------------------
# Pure adherence helpers
# ---------------------------------------------------------------------------


def test_haversine_and_location_age_tolerate_z():
    meters = adherence.haversine_m(STATION[0], STATION[1], STATION[0], STATION[1])
    assert meters == 0.0
    far = adherence.haversine_m(STATION[0], STATION[1], HOME[0], HOME[1])
    assert 2000.0 < far < 3500.0

    now = datetime(2026, 12, 17, 18, 30)
    assert adherence.location_age_minutes(
        {"updated_at": "2026-12-17T18:00:00Z"}, now
    ) == 30.0
    assert adherence.location_age_minutes({"updated_at": ""}, now) is None
    assert adherence.location_age_minutes({"updated_at": "not-a-date"}, now) is None
    assert adherence.is_location_fresh(
        {"updated_at": "2026-12-17T18:00:00"}, now, max_age_minutes=30.0
    ) is True
    assert adherence.is_location_fresh(
        {"updated_at": "2026-12-17T17:59:00"}, now
    ) is False
    assert adherence.is_location_fresh(None, now) is False


def test_before_at_destination_is_arrived():
    now = datetime(2026, 12, 17, 18, 30)
    block = _block()
    inside = _location(
        "천안역",
        now=now,
        lat=STATION[0] + 0.001,
        lng=STATION[1],
    )
    finding = adherence.evaluate_event_adherence(block, [block], inside, now, PROFILE)

    assert finding["status"] == "ARRIVED"
    assert finding["phase"] == "before"
    assert finding["at_destination"] is True
    assert finding["needs_action"] is False
    assert finding["distance_m"] <= adherence.ARRIVAL_RADIUS_M

    label_only_block = _block(lat=None, lng=None)
    label_only_loc = _location("천안역", now=now)
    assert adherence.is_at_destination(label_only_block, label_only_loc) is True


def test_before_far_with_enough_time_is_on_track():
    now = datetime(2026, 12, 17, 18, 30)
    block = _block()
    loc = _location("집", now=now)
    finding = adherence.evaluate_event_adherence(block, [block], loc, now, PROFILE)

    assert finding["status"] == "ON_TRACK"
    assert finding["needs_action"] is False
    assert finding["delay_minutes"] == 0
    assert finding["plan"] is not None
    assert finding["eta"] == finding["plan"]["end_at"]
    assert finding["eta"] <= "2026-12-17T19:00:00"
    assert "시간에 맞춰 도착" in finding["message"]


def test_before_at_risk_soft_rounds_shift_and_preserves_duration():
    now = datetime(2026, 12, 17, 18, 55)
    block = _block(flexibility="SOFT")
    loc = _location("집", now=now)
    finding = adherence.evaluate_event_adherence(block, [block], loc, now, PROFILE)

    assert finding["status"] == "AT_RISK"
    assert finding["phase"] == "before"
    assert finding["needs_action"] is True
    assert finding["can_auto_shift"] is True
    assert finding["delay_minutes"] >= 1
    assert finding["eta"] == "2026-12-17T19:08:00"
    assert finding["suggested_start"] == "2026-12-17T19:10:00"
    assert finding["suggested_end"] == "2026-12-17T20:10:00"
    assert "19:10" in finding["message"]
    assert "19:08" in finding["message"]
    assert "늦을" in finding["message"]


def test_before_at_risk_hard_keeps_event_time_and_warns():
    now = datetime(2026, 12, 17, 18, 55)
    block = _block(flexibility="HARD", title="저녁 약속")
    loc = _location("집", now=now)
    finding = adherence.evaluate_event_adherence(block, [block], loc, now, PROFILE)

    assert finding["status"] == "AT_RISK"
    assert finding["needs_action"] is True
    assert finding["can_auto_shift"] is False
    assert finding["delay_minutes"] >= 1
    assert finding["suggested_start"] == "2026-12-17T19:10:00"
    assert finding["suggested_end"] == "2026-12-17T20:10:00"
    assert "지각" in finding["message"]
    assert "일정은 유지" in finding["message"]


def test_before_at_risk_taxi_profile_uses_taxi_eta():
    now = datetime(2026, 12, 17, 18, 55)
    block = _block(flexibility="HARD")
    loc = _location("집", now=now)
    taxi_profile = {"preferred_transport": "TAXI_ALLOWED", "buffer_minutes": 5}
    finding = adherence.evaluate_event_adherence(
        block, [block], loc, now, taxi_profile
    )

    assert finding["status"] == "AT_RISK"
    assert finding["plan"]["mode"] == "TAXI"
    assert finding["eta"] == "2026-12-17T19:02:00"
    assert finding["suggested_start"] == "2026-12-17T19:05:00"
    assert finding["suggested_end"] == "2026-12-17T20:05:00"
    assert "택시" in finding["message"]


def test_ongoing_at_destination_is_on_track_and_far_is_late():
    now = datetime(2026, 12, 17, 19, 10)
    block = _block(flexibility="SOFT")
    at_dest = _location("천안역", now=now)
    on_track = adherence.evaluate_event_adherence(block, [block], at_dest, now, PROFILE)
    assert on_track["status"] == "ON_TRACK"
    assert on_track["phase"] == "ongoing"
    assert on_track["needs_action"] is False

    loc = _location("집", now=now)
    soft = adherence.evaluate_event_adherence(block, [block], loc, now, PROFILE)
    assert soft["status"] == "LATE"
    assert soft["phase"] == "ongoing"
    assert soft["needs_action"] is True
    assert soft["can_auto_shift"] is True
    assert soft["delay_minutes"] == 10
    assert soft["eta"] == "2026-12-17T19:23:00"
    assert soft["suggested_start"] == "2026-12-17T19:25:00"
    assert soft["suggested_end"] == "2026-12-17T20:25:00"
    assert soft["will_miss"] is False

    hard_block = _block(flexibility="HARD")
    hard = adherence.evaluate_event_adherence(hard_block, [hard_block], loc, now, PROFILE)
    assert hard["status"] == "LATE"
    assert hard["needs_action"] is True
    assert hard["can_auto_shift"] is False
    assert "지각" in hard["message"]

    will_miss_block = _block(flexibility="SOFT", end="19:15")
    will_miss = adherence.evaluate_event_adherence(
        will_miss_block, [will_miss_block], loc, now, PROFILE
    )
    assert will_miss["status"] == "LATE"
    assert will_miss["will_miss"] is True


def test_ended_at_destination_attended_and_far_fresh_missed():
    now = datetime(2026, 12, 17, 20, 10)
    block = _block(flexibility="HARD")
    at_dest = _location("천안역", now=now)
    attended = adherence.evaluate_event_adherence(block, [block], at_dest, now, PROFILE)
    assert attended["status"] == "ATTENDED"
    assert attended["phase"] == "ended"
    assert attended["needs_action"] is False

    far = _location("집", now=now)
    missed = adherence.evaluate_event_adherence(block, [block], far, now, PROFILE)
    assert missed["status"] == "MISSED"
    assert missed["needs_action"] is True
    assert missed["can_auto_shift"] is False
    assert "도착하지 못한" in missed["message"]


def test_stale_location_never_reports_missed_or_action():
    now = datetime(2026, 12, 17, 20, 10)
    block = _block(flexibility="HARD")
    stale_far = _location("집", now=now, updated_at="2026-12-17T18:00:00")
    stale_here = _location("천안역", now=now, updated_at="2026-12-17T18:00:00")
    for loc in (stale_far, stale_here):
        finding = adherence.evaluate_event_adherence(block, [block], loc, now, PROFILE)
        assert finding["status"] == "STALE_LOCATION"
        assert finding["needs_action"] is False
        assert finding["status"] != "MISSED"


def test_no_location_or_malformed_inputs_are_unknown():
    now = datetime(2026, 12, 17, 18, 30)
    block = _block()
    assert adherence.evaluate_event_adherence(block, [block], None, now, PROFILE)["status"] == "UNKNOWN"
    assert adherence.evaluate_event_adherence(block, [block], {}, now, PROFILE)["status"] == "UNKNOWN"
    assert (
        adherence.evaluate_event_adherence(
            block, [block], {"lat": None, "lng": None, "label": "집"}, now, PROFILE
        )["status"]
        == "UNKNOWN"
    )
    no_dest = _block(location="")
    loc = _location("집", now=now)
    assert adherence.evaluate_event_adherence(no_dest, [no_dest], loc, now, PROFILE)["status"] == "UNKNOWN"


def test_evaluate_schedule_adherence_filters_and_sorts():
    now = datetime(2026, 12, 17, 18, 30)
    blocks = [
        _block("blk_travel", flexibility="TRAVEL", start="18:40", end="18:50", location=""),
        _block("blk_canceled", status="CANCELED", start="18:50", end="19:00"),
        _block("blk_old", start="16:00", end="16:30"),
        _block("blk_far", start="23:30", end="23:55"),
        _block("blk_b", start="19:30", end="20:00"),
        _block("blk_a", start="19:00", end="20:00"),
    ]
    findings = adherence.evaluate_schedule_adherence(blocks, None, now, PROFILE)

    assert [f["block_id"] for f in findings] == ["blk_a", "blk_b"]
    assert all(f["status"] == "UNKNOWN" for f in findings)


def test_pick_adherence_target_and_has_active_events():
    findings = [
        {"block_id": "a", "phase": "before", "status": "ON_TRACK", "needs_action": False},
        {"block_id": "b", "phase": "before", "status": "AT_RISK", "needs_action": True},
        {"block_id": "c", "phase": "ongoing", "status": "LATE", "needs_action": True},
    ]
    assert adherence.pick_adherence_target(findings)["block_id"] == "b"
    assert adherence.pick_adherence_target(findings[:1])["block_id"] == "a"
    assert adherence.pick_adherence_target([findings[2] | {"needs_action": False}]) is None
    assert adherence.pick_adherence_target([]) is None

    now = datetime(2026, 12, 17, 18, 30)
    ongoing = _block("blk_now", start="18:00", end="19:00")
    assert adherence.has_active_events([ongoing], now) is True
    ended = _block("blk_old", start="16:00", end="17:00")
    assert adherence.has_active_events([ended], now) is False
    future = _block("blk_future", start="21:00", end="22:00")
    assert adherence.has_active_events([future], now, horizon_hours=4.0) is True
    assert adherence.has_active_events([future], now, horizon_hours=2.0) is False


# ---------------------------------------------------------------------------
# Deterministic hook integration
# ---------------------------------------------------------------------------


def test_adherence_check_soft_auto_shifts_and_policy_allows(client):
    block = _block("blk_soft", flexibility="SOFT")
    db.upsert_schedule_blocks([block], replace_all=True)
    _set_device_location(HOME[0], HOME[1], "집", "2026-12-17T18:50:00")
    now = datetime(2026, 12, 17, 18, 55)
    event = {
        "id": "hook_soft",
        "event_type": "time.adherence_check",
        "source": "time_hook",
        "created_at": "2026-12-17T18:55:00",
        "payload": {"event_id": "blk_soft", "checkpoint": "pre10", "minutes_left": 5.0},
    }

    decision = automation._deterministic_hook_decision(event, now=now)

    assert decision["decision_type"] == "ACTION_PROPOSED"
    assert decision["confidence"] == 0.95
    after = {b["id"]: b for b in decision["after_blocks"]}
    shifted = after["blk_soft"]
    assert shifted["start_time"] == "2026-12-17T19:10:00"
    assert shifted["end_time"] == "2026-12-17T20:10:00"
    assert shifted["status"] == "DELAYED"
    assert shifted["date"] == DAY
    travel = after["blk_travel_blk_soft"]
    assert travel["flexibility"] == "TRAVEL"
    assert travel["location_name"] == "집 → 천안역"
    assert travel["travel_plan"]["end_at"] == travel["end_time"]
    assert travel["end_time"] == "2026-12-17T19:08:00"
    assert decision["diff_summary"] == decision["reply_draft"]
    assert "19:10" in decision["diff_summary"]
    assert "19:08" in decision["diff_summary"]

    allowed, reason = policy.evaluate_auto_apply("time.adherence_check", decision)
    assert allowed is True, reason


def test_adherence_check_hard_keeps_event_and_allows_travel_only(client):
    block = _block("blk_hard", flexibility="HARD")
    db.upsert_schedule_blocks([block], replace_all=True)
    _set_device_location(HOME[0], HOME[1], "집", "2026-12-17T18:50:00")
    now = datetime(2026, 12, 17, 18, 55)
    event = {
        "id": "hook_hard",
        "event_type": "time.adherence_check",
        "source": "time_hook",
        "created_at": "2026-12-17T18:55:00",
        "payload": {"event_id": "blk_hard", "checkpoint": "pre10", "minutes_left": 5.0},
    }

    decision = automation._deterministic_hook_decision(event, now=now)

    assert decision["decision_type"] == "ACTION_PROPOSED"
    after = {b["id"]: b for b in decision["after_blocks"]}
    hard = after["blk_hard"]
    assert hard["start_time"] == "2026-12-17T19:00:00"
    assert hard["end_time"] == "2026-12-17T20:00:00"
    assert hard["status"] == "CONFIRMED"
    travel = after["blk_travel_blk_hard"]
    assert travel["flexibility"] == "TRAVEL"
    assert travel["location_name"] == "집 → 천안역"
    assert travel["start_time"] == "2026-12-17T18:55:00"
    assert travel["end_time"] == "2026-12-17T19:08:00"
    assert travel["status"] == "TENTATIVE"
    assert "지각" in decision["reply_draft"]
    assert "일정은 유지" in decision["reply_draft"]

    allowed, reason = policy.evaluate_auto_apply("time.adherence_check", decision)
    assert allowed is True, reason
    assert reason == "travel-only block changes"


def test_adherence_check_on_track_returns_no_change(client):
    block = _block("blk_ontrack", flexibility="SOFT")
    db.upsert_schedule_blocks([block], replace_all=True)
    _set_device_location(HOME[0], HOME[1], "집", "2026-12-17T18:25:00")
    now = datetime(2026, 12, 17, 18, 30)
    event = {
        "id": "hook_ok",
        "event_type": "time.adherence_check",
        "source": "time_hook",
        "created_at": "2026-12-17T18:30:00",
        "payload": {"event_id": "blk_ontrack", "checkpoint": "pre30", "minutes_left": 30.0},
    }

    decision = automation._deterministic_hook_decision(event, now=now)

    assert decision["decision_type"] == "NO_CHANGE"
    assert decision["after_blocks"] == []


def test_event_ended_fresh_far_location_holds_for_confirmation(client):
    block = _block("blk_done", flexibility="HARD")
    db.upsert_schedule_blocks([block], replace_all=True)
    _set_device_location(HOME[0], HOME[1], "집", "2026-12-17T20:05:00")
    now = datetime(2026, 12, 17, 20, 10)
    event = {
        "id": "hook_ended_missed",
        "event_type": "time.event_ended",
        "source": "time_hook",
        "created_at": "2026-12-17T20:10:00",
        "payload": {"event_id": "blk_done"},
    }

    decision = automation._deterministic_hook_decision(event, now=now)

    assert decision["decision_type"] == "HOLD"
    assert decision["reason"] == "일정에 참석하지 못한 것으로 보입니다."
    assert decision["after_blocks"] == []
    assert decision["requires_approval"] is False
    assert "도착하지 못한" in decision["reply_draft"]
    assert "완료 처리할까요" in decision["reply_draft"]


def test_event_ended_at_destination_completes(client):
    block = _block("blk_done", flexibility="HARD")
    db.upsert_schedule_blocks([block], replace_all=True)
    _set_device_location(STATION[0], STATION[1], "천안역", "2026-12-17T20:05:00")
    now = datetime(2026, 12, 17, 20, 10)
    event = {
        "id": "hook_ended_ok",
        "event_type": "time.event_ended",
        "source": "time_hook",
        "created_at": "2026-12-17T20:10:00",
        "payload": {"event_id": "blk_done"},
    }

    decision = automation._deterministic_hook_decision(event, now=now)

    assert decision["decision_type"] == "ACTION_PROPOSED"
    after = {b["id"]: b for b in decision["after_blocks"]}
    assert after["blk_done"]["status"] == "COMPLETED"


def test_evaluate_time_hooks_enqueues_each_checkpoint_once(client):
    now = datetime(2026, 12, 17, 12, 0, 0)
    blocks = [
        _block("blk_pre30", start="12:20", end="13:00"),
        _block("blk_pre10", start="12:05", end="13:00"),
        _block("blk_start", start="11:55", end="13:00"),
        _block("blk_late10", start="11:40", end="13:00"),
    ]
    db.upsert_schedule_blocks(blocks, replace_all=True)

    created = automation.evaluate_time_hooks(now)
    adherence_events = [
        e for e in created if e["event_type"] == "time.adherence_check"
    ]

    checkpoints = {e["payload"]["event_id"]: e["payload"]["checkpoint"] for e in adherence_events}
    assert checkpoints == {
        "blk_pre30": "pre30",
        "blk_pre10": "pre10",
        "blk_start": "start",
        "blk_late10": "late10",
    }
    for event in adherence_events:
        assert event["source"] == "time_hook"
        assert set(event["payload"]) == {"event_id", "checkpoint", "minutes_left"}
        assert event["dedupe_key"].startswith(f"adherence:{DAY}:")
        assert event["dedupe_key"].endswith(event["payload"]["checkpoint"])

    assert automation.evaluate_time_hooks(now) == []

    all_hooks = hooks_store.list_hook_events(limit=200)
    stored = [e for e in all_hooks if e["event_type"] == "time.adherence_check"]
    assert len(stored) == 4


def test_run_cycle_skips_travel_replan_for_adherence(client, monkeypatch):
    fixed_now = datetime(2026, 12, 17, 19, 15)
    monkeypatch.setattr(automation, "_now", lambda: fixed_now)
    block = _block("blk_cycle", flexibility="SOFT", start="19:00", end="20:00")
    db.upsert_schedule_blocks([block], replace_all=True)
    _set_device_location(HOME[0], HOME[1], "집", "2026-12-17T19:10:00")

    calls: list[dict] = []

    def stub_approve(decision_id: str, **kwargs):
        calls.append({"decision_id": decision_id, **kwargs})
        return None

    result = automation.run_cycle(approve_fn=stub_approve, now=fixed_now)

    assert result["ok"] is True
    assert result["processed"] >= 1
    assert [e["event_type"] for e in result["events"]] == ["time.adherence_check"]
    assert result["events"][0]["status"] == "APPLIED"
    assert calls, "approve_fn should be invoked for auto-applied adherence decision"
    assert calls[0]["replan_travel"] is False


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def test_api_adherence_returns_items_shape(client):
    now = datetime.now().replace(microsecond=0)
    start = (now + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S")
    end = (now + timedelta(minutes=80)).strftime("%Y-%m-%dT%H:%M:%S")
    db.create_schedule_block(
        {
            "id": "blk_api_adherence",
            "date": now.strftime("%Y-%m-%d"),
            "title": "점검 일정",
            "start_time": start,
            "end_time": end,
            "flexibility": "SOFT",
            "location_name": "천안역",
            "lat": STATION[0],
            "lng": STATION[1],
        }
    )

    response = client.get("/api/adherence")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["generated_at"]
    assert isinstance(payload["items"], list)
    assert payload["items"]
    for item in payload["items"]:
        assert item["block_id"]
        assert item["status"]
        assert item["message"]
    assert any(item["block_id"] == "blk_api_adherence" for item in payload["items"])


def test_recently_ended_block_stays_open_for_missed_detection(client, monkeypatch):
    from datetime import timezone

    fixed = datetime(2026, 12, 17, 20, 10, 0, tzinfo=timezone(timedelta(hours=9)))
    monkeypatch.setattr(db, "_kst_now", lambda: fixed)

    db.create_schedule_block(
        _block(
            "blk_recent_ended",
            title="막 끝난 약속",
            start="19:00",
            end="20:00",
            status="CONFIRMED",
        )
    )
    db.create_schedule_block(
        _block(
            "blk_old_ended",
            title="오래된 약속",
            start="18:20",
            end="19:10",
            status="CONFIRMED",
        )
    )

    db.evaluate_routines_and_completions()

    recent = db.get_schedule_block("blk_recent_ended")
    old = db.get_schedule_block("blk_old_ended")
    assert recent is not None and recent["status"] == "CONFIRMED"
    assert old is not None and old["status"] == "COMPLETED"
