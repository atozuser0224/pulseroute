from __future__ import annotations

from backend import hooks_store, policy


DAY = "2026-12-17"


def _block(
    block_id: str,
    flexibility: str,
    *,
    location: str = "천안역",
    start: str = "18:30",
    title: str = "이동",
    status: str = "CONFIRMED",
) -> dict[str, str]:
    return {
        "id": block_id,
        "date": DAY,
        "title": title,
        "start_time": f"{DAY}T{start}:00",
        "end_time": f"{DAY}T{start}:00",
        "location_name": location,
        "flexibility": flexibility,
        "status": status,
    }


def _decision(
    before: list[dict[str, str]],
    after: list[dict[str, str]],
    *,
    confidence: float | None = None,
) -> dict:
    payload: dict = {"before_blocks": before, "after_blocks": after}
    if confidence is not None:
        payload["confidence"] = confidence
    return payload


# ---------------------------------------------------------------------------
# TRAVEL-only baseline rule
# ---------------------------------------------------------------------------


def test_travel_only_change_is_allowed():
    decision = {
        "before_blocks": [_block("blk_travel_dinner", "TRAVEL", location="천안역")],
        "after_blocks": [_block("blk_travel_dinner", "TRAVEL", location="신부동 터미널")],
    }

    allowed, reason = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is True, reason


def test_travel_block_added_is_allowed():
    decision = {
        "before_blocks": [],
        "after_blocks": [_block("blk_travel_dinner", "TRAVEL", location="신부동 터미널")],
    }

    allowed, _ = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is True


def test_travel_block_removed_is_allowed():
    decision = {
        "before_blocks": [_block("blk_travel_dinner", "TRAVEL")],
        "after_blocks": [],
    }

    allowed, _ = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is True


def test_travel_change_with_unchanged_hard_block_is_allowed():
    dinner = _block("blk_dinner", "HARD", location="천안역", start="19:00", title="저녁 약속")
    decision = {
        "before_blocks": [
            _block("blk_travel_dinner", "TRAVEL", location="천안역"),
            dinner,
        ],
        "after_blocks": [
            _block("blk_travel_dinner", "TRAVEL", location="신부동 터미널"),
            dinner,
        ],
    }

    allowed, _ = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is True


def test_unchanged_blocks_are_denied():
    block = _block("blk_travel_dinner", "TRAVEL")
    decision = {"before_blocks": [block], "after_blocks": [dict(block)]}

    allowed, reason = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is False
    assert reason == "no block changes"


# ---------------------------------------------------------------------------
# Existing notification.received denials that still apply
# ---------------------------------------------------------------------------


def test_hard_block_change_is_denied():
    decision = {
        "before_blocks": [_block("blk_dinner", "HARD", start="19:00", title="저녁 약속")],
        "after_blocks": [_block("blk_dinner", "HARD", start="19:30", title="저녁 약속")],
    }

    allowed, reason = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is False
    assert "TRAVEL" in reason


def test_soft_block_location_change_is_denied():
    decision = {
        "before_blocks": [_block("blk_workout", "SOFT", location="집 앞 헬스장", title="운동")],
        "after_blocks": [_block("blk_workout", "SOFT", location="신부동 센터", title="운동")],
    }

    allowed, _ = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is False


def test_soft_block_field_change_on_notification_is_denied():
    decision = _decision(
        [_block("blk_workout", "SOFT", location="집 앞 헬스장", title="운동")],
        [_block("blk_workout", "SOFT", location="집 앞 헬스장", title="근력 운동")],
        confidence=0.99,
    )

    allowed, _ = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is False


def test_mixed_travel_and_appointment_change_is_denied():
    decision = {
        "before_blocks": [
            _block("blk_travel_dinner", "TRAVEL", location="천안역"),
            _block("blk_dinner", "HARD", start="19:00", title="저녁 약속"),
        ],
        "after_blocks": [
            _block("blk_travel_dinner", "TRAVEL", location="신부동 터미널"),
            _block("blk_dinner", "HARD", start="19:30", title="저녁 약속"),
        ],
    }

    allowed, _ = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is False


def test_added_appointment_alongside_travel_is_denied():
    decision = _decision(
        [],
        [
            _block("blk_travel_dinner", "TRAVEL"),
            _block("blk_dinner", "HARD", start="19:00", title="저녁 약속"),
        ],
        confidence=0.99,
    )

    allowed, _ = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is False


# ---------------------------------------------------------------------------
# time.event_ended
# ---------------------------------------------------------------------------


def test_event_ended_completed_status_is_allowed():
    before = [_block("blk_dinner", "HARD", start="19:00", title="저녁 약속")]
    after = [
        _block("blk_dinner", "HARD", start="19:00", title="저녁 약속", status="COMPLETED")
    ]

    allowed, reason = policy.evaluate_auto_apply("time.event_ended", _decision(before, after))

    assert allowed is True, reason


def test_event_ended_with_travel_change_is_allowed():
    before = [
        _block("blk_travel_dinner", "TRAVEL"),
        _block("blk_dinner", "SOFT", start="19:00", title="저녁 약속"),
    ]
    after = [
        _block("blk_travel_dinner", "TRAVEL", location="신부동 터미널"),
        _block("blk_dinner", "SOFT", start="19:00", title="저녁 약속", status="COMPLETED"),
    ]

    allowed, reason = policy.evaluate_auto_apply("time.event_ended", _decision(before, after))

    assert allowed is True, reason


def test_event_ended_non_completed_status_is_denied():
    before = [_block("blk_dinner", "HARD", start="19:00", title="저녁 약속")]
    after = [
        _block("blk_dinner", "HARD", start="19:00", title="저녁 약속", status="CANCELLED")
    ]

    allowed, _ = policy.evaluate_auto_apply("time.event_ended", _decision(before, after))

    assert allowed is False


def test_event_ended_other_field_change_is_denied():
    before = [_block("blk_dinner", "SOFT", start="19:00", title="저녁 약속")]
    after = [
        _block("blk_dinner", "SOFT", start="19:30", title="저녁 약속", status="COMPLETED")
    ]

    allowed, _ = policy.evaluate_auto_apply("time.event_ended", _decision(before, after))

    assert allowed is False


def test_event_ended_added_or_removed_block_is_denied():
    added = _decision(
        [],
        [_block("blk_dinner", "SOFT", start="19:00", title="저녁 약속", status="COMPLETED")],
    )
    removed = _decision(
        [_block("blk_dinner", "SOFT", start="19:00", title="저녁 약속")],
        [],
    )

    allowed_added, _ = policy.evaluate_auto_apply("time.event_ended", added)
    allowed_removed, _ = policy.evaluate_auto_apply("time.event_ended", removed)

    assert allowed_added is False
    assert allowed_removed is False


# ---------------------------------------------------------------------------
# location.updated / time.departure_window
# ---------------------------------------------------------------------------


def test_soft_timing_change_is_allowed_for_location_and_departure():
    before = [_block("blk_workout", "SOFT", start="18:30", title="운동")]
    after = [_block("blk_workout", "SOFT", start="18:40", title="운동")]
    decision = _decision(before, after)

    for event_type in ("location.updated", "time.departure_window"):
        allowed, reason = policy.evaluate_auto_apply(event_type, decision)
        assert allowed is True, (event_type, reason)


def test_soft_status_change_is_allowed():
    before = [_block("blk_workout", "SOFT", start="18:30", title="운동")]
    after = [_block("blk_workout", "SOFT", start="18:30", title="운동", status="COMPLETED")]

    allowed, reason = policy.evaluate_auto_apply(
        "location.updated", _decision(before, after)
    )

    assert allowed is True, reason


def test_soft_timing_change_with_travel_change_is_allowed():
    before = [
        _block("blk_travel_workout", "TRAVEL"),
        _block("blk_workout", "SOFT", start="18:30", title="운동"),
    ]
    after = [
        _block("blk_travel_workout", "TRAVEL", location="신부동 센터"),
        _block("blk_workout", "SOFT", start="18:40", title="운동"),
    ]

    allowed, reason = policy.evaluate_auto_apply(
        "location.updated", _decision(before, after)
    )

    assert allowed is True, reason


def test_hard_timing_change_is_denied():
    before = [_block("blk_dinner", "HARD", start="19:00", title="저녁 약속")]
    after = [_block("blk_dinner", "HARD", start="19:20", title="저녁 약속")]

    allowed, _ = policy.evaluate_auto_apply("location.updated", _decision(before, after))

    assert allowed is False


def test_soft_location_or_title_change_is_denied():
    before = [_block("blk_workout", "SOFT", location="집 앞 헬스장", title="운동")]
    after_loc = [_block("blk_workout", "SOFT", location="신부동 센터", title="운동")]
    after_title = [_block("blk_workout", "SOFT", location="집 앞 헬스장", title="근력 운동")]

    allowed_loc, _ = policy.evaluate_auto_apply(
        "location.updated", _decision(before, after_loc)
    )
    allowed_title, _ = policy.evaluate_auto_apply(
        "time.departure_window", _decision(before, after_title)
    )

    assert allowed_loc is False
    assert allowed_title is False


def test_soft_added_block_on_location_update_is_denied():
    decision = _decision(
        [],
        [_block("blk_workout", "SOFT", start="18:30", title="운동")],
    )

    allowed, _ = policy.evaluate_auto_apply("location.updated", decision)

    assert allowed is False


# ---------------------------------------------------------------------------
# notification.received high-confidence SOFT additions
# ---------------------------------------------------------------------------


def test_high_confidence_soft_appointment_addition_is_allowed():
    decision = _decision(
        [],
        [_block("blk_workout", "SOFT", location="집 앞 헬스장", start="18:30", title="운동")],
        confidence=0.92,
    )

    allowed, reason = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is True, reason


def test_soft_addition_with_travel_change_is_allowed():
    decision = _decision(
        [_block("blk_travel_workout", "TRAVEL")],
        [
            _block("blk_travel_workout", "TRAVEL", location="집 앞 헬스장"),
            _block("blk_workout", "SOFT", location="집 앞 헬스장", start="18:30", title="운동"),
        ],
        confidence=0.95,
    )

    allowed, reason = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is True, reason


def test_low_confidence_soft_addition_is_denied():
    decision = _decision(
        [],
        [_block("blk_workout", "SOFT", location="집 앞 헬스장", start="18:30", title="운동")],
        confidence=0.5,
    )

    allowed, reason = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is False
    assert "confidence" in reason


def test_soft_addition_missing_required_field_is_denied():
    decision = _decision(
        [],
        [_block("blk_workout", "SOFT", location="", start="18:30", title="운동")],
        confidence=0.99,
    )

    allowed, _ = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is False


def test_soft_addition_removed_block_is_denied():
    decision = _decision(
        [_block("blk_workout", "SOFT", location="집 앞 헬스장", start="18:30", title="운동")],
        [],
        confidence=0.99,
    )

    allowed, _ = policy.evaluate_auto_apply("notification.received", decision)

    assert allowed is False


def test_other_event_type_non_travel_change_is_denied():
    decision = _decision(
        [],
        [_block("blk_workout", "SOFT", location="집 앞 헬스장", start="18:30", title="운동")],
        confidence=0.99,
    )

    allowed, reason = policy.evaluate_auto_apply("time.review", decision)

    assert allowed is False
    assert "TRAVEL" in reason


def test_automation_auto_apply_defaults_to_true(client):
    assert hooks_store.get_automation_config()["auto_apply"] is True


# ---------------------------------------------------------------------------
# time.adherence_check
# ---------------------------------------------------------------------------


def test_adherence_check_allows_soft_timing_status_and_travel():
    before = [
        _block("blk_travel_workout", "TRAVEL", location="집 앞 헬스장"),
        _block("blk_workout", "SOFT", start="18:30", title="운동"),
    ]
    after = [
        _block("blk_travel_workout", "TRAVEL", location="신부동 센터"),
        _block("blk_workout", "SOFT", start="18:40", title="운동", status="DELAYED"),
    ]

    allowed, reason = policy.evaluate_auto_apply(
        "time.adherence_check", _decision(before, after)
    )

    assert allowed is True, reason


def test_adherence_check_denies_hard_timing_change():
    before = [_block("blk_dinner", "HARD", start="19:00", title="저녁 약속")]
    after = [_block("blk_dinner", "HARD", start="19:10", title="저녁 약속")]

    allowed, _ = policy.evaluate_auto_apply(
        "time.adherence_check", _decision(before, after)
    )

    assert allowed is False


def test_adherence_check_denies_soft_location_change():
    before = [_block("blk_workout", "SOFT", location="집 앞 헬스장", title="운동")]
    after = [_block("blk_workout", "SOFT", location="신부동 센터", title="운동")]

    allowed, _ = policy.evaluate_auto_apply(
        "time.adherence_check", _decision(before, after)
    )

    assert allowed is False
