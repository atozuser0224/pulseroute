from __future__ import annotations

from backend import db
from backend.agent import appointment_nlu
from backend.agent.deep_agent import _find_ambiguous_hour, _resolve_ambiguous_hour


def _seed_user_day(reset_db) -> str:
    reset_db()
    db.reset_db_from_seed()
    day = db.today_str()
    db.upsert_schedule_blocks(
        [
            {
                "id": "blk_python",
                "date": day,
                "title": "파이썬 (8공815)",
                "start_time": f"{day}T10:00:00",
                "end_time": f"{day}T13:00:00",
                "flexibility": "HARD",
                "location_name": "대학 캠퍼스",
                "lat": 36.8336,
                "lng": 127.1792,
                "status": "COMPLETED",
                "related_room": "",
                "updated_at": db.now_iso(),
            },
            {
                "id": "blk_r",
                "date": day,
                "title": "R프로그래밍 (8공814)",
                "start_time": f"{day}T14:00:00",
                "end_time": f"{day}T17:00:00",
                "flexibility": "HARD",
                "location_name": "대학 캠퍼스",
                "lat": 36.8336,
                "lng": 127.1792,
                "status": "CONFIRMED",
                "related_room": "",
                "updated_at": db.now_iso(),
            },
        ],
        replace_all=True,
    )
    return day


def _ingest(client, *, room: str, sender: str, text: str, timestamp: str) -> dict:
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


def test_korean_hour_words_and_afternoon_context_are_parsed():
    parsed = appointment_nlu.parse_time("한 여섯시?", "2026-12-18")
    assert parsed["has_time"] is True
    assert parsed["ambiguous_hour"] == 6

    parsed_approx = appointment_nlu.parse_time("여섯시쯤?", "2026-12-18")
    assert parsed_approx["ambiguous_hour"] == 6

    assert appointment_nlu.extract_place("경무야 나 교보문고 더 늦게갈거같애..") == "교보문고"
    assert _find_ambiguous_hour("한 여섯시?") == 6
    assert _find_ambiguous_hour("여섯시쯤?") == 6
    assert (
        _resolve_ambiguous_hour(
            6,
            None,
            {},
            base_date="2026-12-18",
            reference_time="2026-12-18T13:40:45",
        )
        == 18
    )
    assert (
        _resolve_ambiguous_hour(
            6,
            None,
            {},
            base_date="2026-12-19",
            reference_time="2026-12-18T13:40:45",
        )
        is None
    )


def test_inseo_six_oclock_followup_becomes_new_appointment(client, reset_db):
    day = _seed_user_day(reset_db)
    _ingest(
        client,
        room="인서누나",
        sender="인서누나",
        text="경무야 나 교보문고 더 늦게갈거같애..",
        timestamp=f"{day}T13:38:56",
    )

    decision = _ingest(
        client,
        room="인서누나",
        sender="인서누나",
        text="한 여섯시?",
        timestamp=f"{day}T13:40:45",
    )

    assert decision["decision_type"] == "ACTION_PROPOSED"
    new_blocks = [
        block
        for block in decision["after_blocks"]
        if block.get("flexibility") == "SOFT"
        and block.get("related_room") == "인서누나"
    ]
    assert len(new_blocks) == 1
    assert new_blocks[0]["date"] == day
    assert new_blocks[0]["start_time"] == f"{day}T18:00:00"
    assert new_blocks[0]["end_time"] == f"{day}T19:00:00"
    assert new_blocks[0]["location_name"] == "교보문고"

    follow_up = _ingest(
        client,
        room="인서누나",
        sender="인서누나",
        text="여섯시쯤?",
        timestamp=f"{day}T17:07:16",
    )
    assert follow_up["decision_type"] == "NO_CHANGE"


def test_time_only_followup_creates_appointment_from_room_context(client, reset_db):
    day = _seed_user_day(reset_db)
    _ingest(
        client,
        room="인서누나",
        sender="인서누나",
        text="경무야 나 교보문고 더 늦게갈거같애..",
        timestamp=f"{day}T13:38:56",
    )

    decision = _ingest(
        client,
        room="인서누나",
        sender="인서누나",
        text="여섯시쯤?",
        timestamp=f"{day}T17:07:16",
    )

    assert decision["decision_type"] == "ACTION_PROPOSED"
    new_blocks = [
        block
        for block in decision["after_blocks"]
        if block.get("flexibility") == "SOFT"
        and block.get("related_room") == "인서누나"
    ]
    assert len(new_blocks) == 1
    assert new_blocks[0]["start_time"] == f"{day}T18:00:00"
    assert new_blocks[0]["location_name"] == "교보문고"
