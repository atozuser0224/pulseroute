from datetime import date

from backend.agent.appointment_nlu import parse_date


def test_this_week_weekday_does_not_resolve_to_past_date_on_sunday():
    # Sunday 2026-12-20: "이번 주 토요일" must not return yesterday (2026-12-19)
    sunday = date(2026, 12, 20)
    resolved = parse_date("이번 주 토요일 다들 가능?", sunday)
    assert resolved == "2026-12-26"
    assert date.fromisoformat(resolved) >= sunday


def test_this_week_weekday_keeps_upcoming_day_in_same_week():
    # Tuesday 2026-12-15: "이번 주 토요일" stays in the same week (2026-12-19)
    tuesday = date(2026, 12, 15)
    assert parse_date("이번 주 토요일에 보자", tuesday) == "2026-12-19"
