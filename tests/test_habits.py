from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from backend import db, habits
from backend.agent.appointment_nlu import parse_recurrence, next_occurrence_dates


KST = timezone(timedelta(hours=9))


def _block(
    block_id: str,
    *,
    day: date,
    title: str,
    start: str,
    end: str,
    location: str = "집 앞 헬스장",
    flexibility: str = "HARD",
    status: str = "COMPLETED",
    related_room: str = "",
) -> dict:
    return {
        "id": block_id,
        "date": day.isoformat(),
        "title": title,
        "start_time": f"{day.isoformat()}T{start}:00",
        "end_time": f"{day.isoformat()}T{end}:00",
        "flexibility": flexibility,
        "location_name": location,
        "lat": 36.8280,
        "lng": 127.1420,
        "status": status,
        "related_room": related_room,
        "updated_at": db.now_iso(),
    }


def _kst_today() -> date:
    return datetime.now(KST).date()


def _past_weekday_dates(weekday: int, count: int = 3) -> list[date]:
    today = _kst_today()
    # Most recent past occurrence of the weekday, then go backwards weekly.
    days_back = (today.weekday() - weekday) % 7
    if days_back == 0:
        days_back = 7
    first = today - timedelta(days=days_back)
    return [first - timedelta(days=7 * idx) for idx in range(count - 1, -1, -1)]


def test_weekly_habit_pattern_and_upcoming_occurrences():
    tuesday = 1
    dates = _past_weekday_dates(tuesday, 3)
    blocks = [
        _block(f"blk_gym_{idx}", day=d, title="헬스", start="19:00", end="20:00")
        for idx, d in enumerate(dates)
    ]
    now = datetime.combine(dates[-1], datetime.min.time()).replace(hour=21, minute=0)
    result = habits.detect_habits(blocks, now=now)

    patterns = [p for p in result["patterns"] if p["title"] == "헬스"]
    assert len(patterns) == 1
    pattern = patterns[0]
    assert pattern["kind"] == "weekly"
    assert pattern["weekday"] == "화"
    assert pattern["weekday_index"] == tuesday
    assert pattern["start_time"] == "19:00"
    assert pattern["end_time"] == "20:00"
    assert pattern["location_name"] == "집 앞 헬스장"
    assert pattern["occurrences"] == 3
    assert pattern["confidence"] >= 0.85
    assert len(pattern["upcoming"]) == 4
    assert all(
        date.fromisoformat(item["date"]).weekday() == tuesday
        for item in pattern["upcoming"]
    )
    assert all(item["start_time"].endswith("T19:00:00") for item in pattern["upcoming"])


def test_biweekly_and_monthly_patterns_are_detected():
    # Biweekly: 3 occurrences 14 days apart on the same weekday.
    anchor = date(2026, 10, 6)  # Tuesday
    biweekly_blocks = [
        _block(f"blk_bi_{i}", day=anchor + timedelta(days=14 * i), title="알바", start="18:00", end="22:00", location="신부동 터미널")
        for i in range(3)
    ]
    bio = habits.detect_habits(
        biweekly_blocks, now=datetime(2026, 11, 10, 12, 0)
    )
    bi = next(p for p in bio["patterns"] if p["title"] == "알바")
    assert bi["kind"] == "biweekly"
    assert bi["weekday"] == "화"
    assert bi["upcoming"]

    # Monthly: same day-of-month, different weekdays.
    monthly_blocks = [
        _block(f"blk_m_{i}", day=date(2026, 9 + i, 15), title="정기 점검", start="10:00", end="11:00", location="천안역")
        for i in range(3)
    ]
    monthly = habits.detect_habits(
        monthly_blocks, now=datetime(2026, 12, 1, 12, 0)
    )
    mp = next(p for p in monthly["patterns"] if p["title"] == "정기 점검")
    assert mp["kind"] == "monthly"
    assert mp["day_of_month"] == 15
    assert mp["upcoming"]
    assert all(date.fromisoformat(item["date"]).day == 15 for item in mp["upcoming"])


def test_conflicting_future_slot_is_skipped():
    dates = _past_weekday_dates(1, 2)
    blocks = [
        _block(f"blk_gym_{idx}", day=d, title="헬스", start="19:00", end="20:00")
        for idx, d in enumerate(dates)
    ]
    today = _kst_today()
    next_tuesday = today + timedelta(days=((1 - today.weekday()) % 7 or 7))
    blocks.append(
        _block(
            "blk_conflict",
            day=next_tuesday,
            title="수업",
            start="19:00",
            end="20:30",
            location="대학 캠퍼스",
            status="CONFIRMED",
        )
    )
    now = datetime.combine(today, datetime.min.time()).replace(hour=8, minute=0)
    result = habits.detect_habits(blocks, now=now)
    pattern = next(p for p in result["patterns"] if p["title"] == "헬스")
    assert all(item["date"] != next_tuesday.isoformat() for item in pattern["upcoming"])


def test_habits_api_lists_applies_and_dismisses(client, reset_db):
    reset_db()
    dates = _past_weekday_dates(2, 3)  # Wednesday
    for idx, day in enumerate(dates):
        db.create_schedule_block(
            _block(
                f"blk_api_habit_{idx}",
                day=day,
                title="헬스",
                start="19:00",
                end="20:00",
            )
        )

    listing = client.get("/api/habits")
    assert listing.status_code == 200
    payload = listing.json()
    assert payload["ok"] is True
    pattern = next(p for p in payload["patterns"] if p["title"] == "헬스")
    pid = pattern["pattern_id"]
    assert pattern["upcoming"]

    applied = client.post(f"/api/habits/{pid}/apply")
    assert applied.status_code == 200
    body = applied.json()
    assert body["created_count"] >= 1
    assert body["decision_id"].startswith("dec_")
    created_ids = {b["id"] for b in body["blocks"]}
    assert created_ids.issubset({b["id"] for b in body["state"]["schedule_blocks"]})
    assert all(
        b["related_room"] == "HABIT_ROUTINE"
        for b in body["state"]["schedule_blocks"]
        if b["id"] in created_ids
    )
    # Applied pattern no longer has missing upcoming slots.
    after = client.get("/api/habits").json()
    assert all(
        not p.get("upcoming")
        for p in after["patterns"]
        if p["pattern_id"] == pid
    )

    # Undo removes the auto-created habit blocks again.
    undo = client.post(f"/api/decisions/{body['decision_id']}/undo")
    assert undo.status_code == 200
    remaining = {b["id"] for b in undo.json()["state"]["schedule_blocks"]}
    assert not (created_ids & remaining)

    # Dismiss hides the pattern from suggestions.
    dismissed = client.post(f"/api/habits/{pid}/dismiss")
    assert dismissed.status_code == 200
    hidden = client.get("/api/habits").json()
    assert all(p["pattern_id"] != pid for p in hidden["patterns"])


def test_recurrence_parser_and_dates():
    weekly = parse_recurrence("매주 화요일 오후 7시에 강남역에서 보자")
    assert weekly["kind"] == "weekly"
    assert next_occurrence_dates("2026-12-17", weekly) == [
        "2026-12-17",
        "2026-12-24",
        "2026-12-31",
        "2027-01-07",
    ]

    biweekly = parse_recurrence("격주로 금요일 저녁에 만나자")
    assert biweekly["kind"] == "biweekly"
    assert next_occurrence_dates("2026-12-18", biweekly) == [
        "2026-12-18",
        "2027-01-01",
        "2027-01-15",
        "2027-01-29",
    ]

    monthly = parse_recurrence("매월 15일에 정기 점검 하자")
    assert monthly["kind"] == "monthly"
    assert next_occurrence_dates("2026-12-15", monthly) == [
        "2026-12-15",
        "2027-01-15",
        "2027-02-15",
    ]
    assert parse_recurrence("내일 오후 3시에 보자") == {}
