from __future__ import annotations

from datetime import datetime

from backend.scheduler import simulate_reschedule


DAY = "2026-12-17"


def _block(
    block_id: str,
    title: str,
    start: str,
    end: str,
    location: str,
    flexibility: str,
) -> dict:
    return {
        "id": block_id,
        "date": DAY,
        "title": title,
        "start_time": f"{DAY}T{start}:00",
        "end_time": f"{DAY}T{end}:00",
        "location_name": location,
        "flexibility": flexibility,
        "status": "CONFIRMED",
    }


def _assert_no_non_travel_overlap(blocks: list[dict]) -> None:
    events = sorted(
        (block for block in blocks if block["flexibility"] != "TRAVEL"),
        key=lambda block: block["start_time"],
    )
    for earlier, later in zip(events, events[1:]):
        assert datetime.fromisoformat(earlier["end_time"]) <= datetime.fromisoformat(
            later["start_time"]
        ), f"non-travel blocks overlap: {earlier['id']} and {later['id']}"


def test_reschedule_builds_travel_and_keeps_events_non_overlapping():
    blocks = [
        _block("work", "업무", "17:00", "18:30", "천안역", "HARD"),
        _block("dinner", "저녁 약속", "19:00", "20:00", "천안역", "SOFT"),
        _block("workout", "운동", "21:00", "22:00", "천안종합운동장", "SOFT"),
    ]

    result = simulate_reschedule(
        blocks,
        target_event_id="dinner",
        new_start=f"{DAY}T19:00:00",
        new_end=f"{DAY}T20:00:00",
        new_location="신부동 터미널",
        travel_minutes=20,
        buffer_minutes=10,
    )

    after = result["after_blocks"]
    assert any(block["flexibility"] == "TRAVEL" for block in after)
    assert any(block["id"] == "blk_travel_dinner" for block in after)
    _assert_no_non_travel_overlap(after)
    assert blocks[1]["location_name"] == "천안역"  # input is not mutated


def test_hard_constraint_is_preserved_and_conflict_is_reported():
    hard_start, hard_end = f"{DAY}T20:40:00", f"{DAY}T21:10:00"
    blocks = [
        _block("work", "업무", "17:00", "18:30", "천안역", "HARD"),
        _block("dinner", "저녁 약속", "19:00", "20:00", "천안역", "SOFT"),
        {
            **_block("appointment", "고정 일정", "20:40", "21:10", "천안역", "HARD"),
            "start_time": hard_start,
            "end_time": hard_end,
        },
    ]

    result = simulate_reschedule(
        blocks,
        target_event_id="dinner",
        new_start=f"{DAY}T19:30:00",
        new_end=f"{DAY}T21:00:00",
        new_location="신부동 터미널",
        travel_minutes=20,
        buffer_minutes=10,
    )

    hard = next(block for block in result["after_blocks"] if block["id"] == "appointment")
    assert result["hard_conflict"] is True
    assert (hard["start_time"], hard["end_time"]) == (hard_start, hard_end)
