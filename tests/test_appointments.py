from __future__ import annotations

from datetime import datetime, timedelta

from backend import db
from backend.agent.appointment_nlu import extract_place, parse_date, parse_time


def _seed_default_schedule(reset_db) -> None:
    reset_db()
    db.reset_db_from_seed()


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


def _tomorrow() -> str:
    base = datetime.fromisoformat(db.today_str()).date()
    return (base + timedelta(days=1)).isoformat()


def test_new_appointment_from_one_to_one_chat_with_travel(client, reset_db):
    _seed_default_schedule(reset_db)
    tomorrow = _tomorrow()

    db.upsert_schedule_blocks(
        [
            {
                "id": "blk_tomorrow_class",
                "date": tomorrow,
                "title": "오전 수업",
                "start_time": f"{tomorrow}T12:00:00",
                "end_time": f"{tomorrow}T13:00:00",
                "flexibility": "HARD",
                "location_name": "대학 캠퍼스",
                "lat": 36.8336,
                "lng": 127.1792,
                "status": "CONFIRMED",
                "related_room": "캡스톤 팀방",
                "updated_at": db.now_iso(),
            }
        ]
    )
    before = db.get_schedule()

    decision = _ingest(
        client,
        room="민수",
        sender="민수",
        text="내일 오후 3시에 강남역에서 보자",
    )

    assert decision["decision_type"] == "ACTION_PROPOSED"
    assert decision["confidence"] >= 0.9
    after = decision["after_blocks"]
    assert decision["before_blocks"] == before

    new_appointments = [
        block
        for block in after
        if block.get("date") == tomorrow
        and block.get("flexibility") == "SOFT"
        and block.get("id") != "blk_tomorrow_class"
    ]
    assert len(new_appointments) == 1
    new_blk = new_appointments[0]
    assert new_blk["start_time"] == f"{tomorrow}T15:00:00"
    assert new_blk["end_time"] == f"{tomorrow}T16:00:00"
    assert "강남역" in new_blk["location_name"]
    assert new_blk["status"] == "CONFIRMED"
    assert new_blk["related_room"] == "민수"
    assert "민수" in new_blk["title"]

    after_by_id = {block["id"]: block for block in after}
    for original in before:
        assert after_by_id[original["id"]] == original

    travel_id = f"blk_travel_{new_blk['id']}"
    assert travel_id in after_by_id
    travel = after_by_id[travel_id]
    assert travel["flexibility"] == "TRAVEL"
    assert travel["date"] == tomorrow
    assert "강남역" in travel["location_name"]
    assert "새 일정 추가" in decision["diff_summary"]


def test_new_appointment_missing_place_is_held(client, reset_db):
    _seed_default_schedule(reset_db)

    decision = _ingest(
        client,
        room="민수",
        sender="민수",
        text="내일 오후 3시에 보자",
    )

    assert decision["decision_type"] == "HOLD"
    assert decision["requires_approval"] is False
    assert decision["before_blocks"] == decision["after_blocks"]
    draft = decision["reply_draft"]
    assert "어디" in draft or "장소" in draft


def test_bare_hour_without_context_is_held_and_afternoon_resolves(client, reset_db):
    _seed_default_schedule(reset_db)

    held = _ingest(
        client,
        room="민수",
        sender="민수",
        text="내일 3시에 강남역에서 보자",
    )
    assert held["decision_type"] == "HOLD"
    assert "3시" in held["reply_draft"]
    assert "오전" in held["reply_draft"]
    assert "오후" in held["reply_draft"]
    assert held["before_blocks"] == held["after_blocks"]

    _seed_default_schedule(reset_db)
    tomorrow = _tomorrow()
    resolved = _ingest(
        client,
        room="민수",
        sender="민수",
        text="내일 오후 3시에 강남역에서 보자",
    )
    assert resolved["decision_type"] == "ACTION_PROPOSED"
    new_blk = next(
        block
        for block in resolved["after_blocks"]
        if block.get("date") == tomorrow and block.get("flexibility") == "SOFT"
    )
    assert new_blk["start_time"] == f"{tomorrow}T15:00:00"


def test_group_banter_without_commitment_is_silent(client, reset_db):
    _seed_default_schedule(reset_db)

    decision = _ingest(
        client,
        room="단톡방",
        sender="지훈",
        text="언제 밥 한번 먹자 ㅋㅋ",
    )

    assert decision["decision_type"] == "SILENT"


def test_group_explicit_appointment_has_lower_confidence(client, reset_db):
    _seed_default_schedule(reset_db)

    decision = _ingest(
        client,
        room="동기 단톡방",
        sender="지훈",
        text="다음 주 토요일 오후 3시에 강남역에서 모이자",
    )

    assert decision["decision_type"] == "ACTION_PROPOSED"
    assert decision["confidence"] == 0.8
    assert any(
        block.get("flexibility") == "SOFT" and "강남역" in block.get("location_name", "")
        for block in decision["after_blocks"]
    )


def test_new_appointment_hard_conflict_is_held(client, reset_db):
    _seed_default_schedule(reset_db)

    decision = _ingest(
        client,
        room="지민",
        sender="지민",
        text="오늘 오후 7시에 강남역에서 보자",
    )

    assert decision["decision_type"] == "HOLD"
    assert "겹" in decision["reply_draft"]
    assert decision["before_blocks"] == decision["after_blocks"]


def test_delay_message_shifts_existing_appointment_and_travel(client, reset_db):
    _seed_default_schedule(reset_db)
    day = db.today_str()

    decision = _ingest(
        client,
        room="민수",
        sender="민수",
        text="오늘 저녁 7시 약속 30분 늦어질 것 같아",
    )

    assert decision["decision_type"] == "ACTION_PROPOSED"
    after = {block["id"]: block for block in decision["after_blocks"]}
    assert after["blk_dinner"]["start_time"] == f"{day}T19:30:00"
    assert after["blk_dinner"]["end_time"] == f"{day}T21:00:00"
    assert "blk_travel_blk_dinner" in after


def test_recurring_new_appointment_creates_weekly_soft_blocks(client, reset_db):
    _seed_default_schedule(reset_db)

    decision = _ingest(
        client,
        room="민수",
        sender="민수",
        text="매주 다음 주 화요일 오후 3시에 강남역에서 보자",
    )

    assert decision["decision_type"] == "ACTION_PROPOSED"
    assert "매주" in (decision["diff_summary"] or "")
    new_blocks = [
        block
        for block in decision["after_blocks"]
        if block.get("flexibility") == "SOFT"
        and "강남역" in block.get("location_name", "")
        and block.get("related_room") == "민수"
    ]
    assert len(new_blocks) == 4
    dates = sorted(block["date"] for block in new_blocks)
    assert len(set(dates)) == 4
    for prev, nxt in zip(dates, dates[1:]):
        assert (
            datetime.fromisoformat(nxt) - datetime.fromisoformat(prev)
        ).days == 7


def test_date_and_time_parser_cases():
    base = "2026-12-17"

    assert parse_date("오늘 보자", base) == "2026-12-17"
    assert parse_date("금일 만나자", base) == "2026-12-17"
    assert parse_date("지금 출발하자", base) == "2026-12-17"
    assert parse_date("내일 오후 3시에 보자", base) == "2026-12-18"
    assert parse_date("모레 보자", base) == "2026-12-19"
    assert parse_date("이번 주 토요일 어때?", base) == "2026-12-19"
    assert parse_date("다음 주 토요일 어때?", base) == "2026-12-26"
    assert parse_date("12월 20일에 보자", base) == "2026-12-20"
    assert parse_date("12/20 보자", base) == "2026-12-20"
    assert parse_date("2027-01-05 보자", base) == "2027-01-05"

    three_pm = parse_time("내일 오후 3시에 강남역에서 보자", "2026-12-18")
    assert three_pm["start"] == "2026-12-18T15:00:00"

    bare = parse_time("내일 3시에 강남역에서 보자", "2026-12-18")
    assert bare["ambiguous_hour"] == 3 and bare["start"] is None

    evening_range = parse_time("내일 저녁 7시부터 9시까지 보자", "2026-12-18")
    assert evening_range["start"] == "2026-12-18T19:00:00"
    assert evening_range["end"] == "2026-12-18T21:00:00"

    half = parse_time("오후 3시 반에 보자", "2026-12-18")
    assert half["start"] == "2026-12-18T15:30:00"

    assert extract_place("내일 오후 3시에 강남역에서 보자") == "강남역"
    assert extract_place("내일 오후 3시에 보자") is None
