"""Deterministic habit and recurring-appointment detection.

Analyzes schedule history to find repeated weekly, biweekly, and monthly
patterns (time, weekday/day-of-month, duration, place) and proposes future
occurrences that are not yet on the calendar. Pure/offline: no LLM or network
calls.
"""

from __future__ import annotations

import hashlib
import re
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any

_WEEKDAY_KO = ("월", "화", "수", "목", "금", "토", "일")
_TIME_TOLERANCE_MIN = 45
_TITLE_ALIASES: dict[str, str] = {}
for _canon, _aliases in {
    "운동": ("운동", "헬스", "헬스장", "gym", "pt", "필라테스", "요가", "러닝", "조깅"),
    "알바": ("알바", "아르바이트", "근무", "근로"),
}.items():
    for _alias in _aliases:
        _TITLE_ALIASES[_alias] = _canon

_EXCLUDED_ROOMS = {"WEEKLY_ROUTINE", "HABIT_ROUTINE"}


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        match = re.match(r"^(\d{1,2}):(\d{2})", raw)
        if not match:
            return None
        return datetime(2000, 1, 1, int(match.group(1)), int(match.group(2)))
    return parsed.replace(tzinfo=None)


def _compact_title(value: Any) -> str:
    return re.sub(r"[\s\[\]\(\)\{\}·•・,.\-_/!?~]+", "", str(value or "").lower())


def canonical_title(title: Any) -> str:
    compact = _compact_title(title)
    return _TITLE_ALIASES.get(compact, compact)


def _fmt_hm(minutes: int) -> str:
    minutes = max(0, min(23 * 60 + 59, int(round(minutes / 5.0) * 5)))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _minutes_from_hm(value: str) -> int:
    parts = str(value or "").split(":")
    if len(parts) < 2:
        return 0
    return (int(parts[0]) % 24) * 60 + int(parts[1]) % 60


def _median_int(values: list[int], fallback: int = 0) -> int:
    if not values:
        return fallback
    return int(round(statistics.median(values)))


def _add_months(base: date, months: int) -> date:
    month_index = (base.month - 1) + months
    year = base.year + month_index // 12
    month = month_index % 12 + 1
    # Clamp to the last day of shorter months.
    day = base.day
    while day > 28:
        try:
            return date(year, month, day)
        except ValueError:
            day -= 1
    return date(year, month, day)


def _collect_records(blocks: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        if str(block.get("flexibility") or "").upper() == "TRAVEL":
            continue
        status = str(block.get("status") or "").upper()
        if status in {"CANCELED", "MISSED"}:
            continue
        if str(block.get("related_room") or "").upper() in _EXCLUDED_ROOMS:
            continue
        start = _parse_dt(block.get("start_time"))
        if start is None:
            continue
        end = _parse_dt(block.get("end_time"))
        if end is None or end <= start:
            end = start + timedelta(hours=1)
        raw_date = str(block.get("date") or "")[:10]
        try:
            day = date.fromisoformat(raw_date)
        except ValueError:
            day = start.date()
        if day < today - timedelta(days=120) or day > today + timedelta(days=60):
            continue
        title_raw = str(block.get("title") or "").strip()
        if not title_raw:
            continue
        start_min = start.hour * 60 + start.minute
        duration = max(15, int((end - start).total_seconds() // 60))
        records.append(
            {
                "date": day,
                "start_min": start_min,
                "end_min": min(23 * 60 + 59, start_min + duration),
                "duration": duration,
                "weekday": day.weekday(),
                "title_raw": title_raw,
                "canon": canonical_title(title_raw),
                "location": str(block.get("location_name") or "").strip(),
                "flexibility": str(block.get("flexibility") or "SOFT").upper(),
                "status": status,
            }
        )
    return records


def _time_clusters(records: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    ordered = sorted(records, key=lambda r: r["start_min"])
    clusters: list[list[dict[str, Any]]] = []
    centers: list[float] = []
    for record in ordered:
        placed = False
        for idx, center in enumerate(centers):
            if abs(record["start_min"] - center) <= _TIME_TOLERANCE_MIN:
                clusters[idx].append(record)
                centers[idx] = statistics.mean(r["start_min"] for r in clusters[idx])
                placed = True
                break
        if not placed:
            clusters.append([record])
            centers.append(float(record["start_min"]))
    return clusters


def _unique_by_date(records: list[dict[str, Any]]) -> dict[date, dict[str, Any]]:
    by_date: dict[date, dict[str, Any]] = {}
    for record in sorted(records, key=lambda r: r["date"]):
        by_date.setdefault(record["date"], record)
    return by_date


def _pattern_id(
    kind: str,
    canon: str,
    start_hm: str,
    location: str,
    weekday: int | None,
    day_of_month: int | None,
) -> str:
    key = f"{kind}|{canon}|{weekday}|{day_of_month}|{start_hm}|{location}"
    return "habit_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]


def _build_pattern(
    kind: str,
    records: list[dict[str, Any]],
    *,
    weekday: int | None,
    day_of_month: int | None,
    anchor_date: date,
) -> dict[str, Any] | None:
    if len(records) < 2:
        return None
    start_min = _median_int([r["start_min"] for r in records])
    duration = max(15, _median_int([r["duration"] for r in records], 60))
    end_min = min(23 * 60 + 59, start_min + duration)
    start_hm = _fmt_hm(start_min)
    end_hm = _fmt_hm(end_min)
    title_counts = Counter(r["title_raw"] for r in records)
    title = title_counts.most_common(1)[0][0]
    canon = canonical_title(title)
    locations = Counter(r["location"] for r in records if r["location"])
    location = locations.most_common(1)[0][0] if locations else "장소 미정"
    hard_count = sum(1 for r in records if r["flexibility"] == "HARD")
    flexibility = "HARD" if hard_count >= len(records) / 2 else "SOFT"
    location_ratio = (
        max(Counter(r["location"] for r in records if r["location"]).values()) / len(records)
        if any(r["location"] for r in records)
        else 0.0
    )
    time_spread = max(r["start_min"] for r in records) - min(r["start_min"] for r in records)
    count = len(records)
    confidence = min(0.97, 0.42 + 0.16 * count)
    if time_spread <= 15:
        confidence = min(0.97, confidence + 0.02)
    if location_ratio >= 0.8:
        confidence = min(0.97, confidence + 0.02)
    confidence = round(confidence, 2)
    pattern_key = _pattern_id(
        kind, canon, start_hm, location, weekday, day_of_month
    )
    sorted_records = sorted(records, key=lambda r: r["date"])
    evidence = []
    for item in sorted_records[-6:]:
        wd = _WEEKDAY_KO[item["weekday"]]
        loc_suffix = f" · {item['location']}" if item["location"] else ""
        evidence.append(
            f"{item['date'].isoformat()}({wd}) {_fmt_hm(item['start_min'])}{loc_suffix}"
        )
    return {
        "pattern_id": pattern_key,
        "kind": kind,
        "frequency": kind,
        "title": title,
        "canonical_title": canon,
        "weekday": _WEEKDAY_KO[weekday] if weekday is not None else None,
        "weekday_index": weekday,
        "day_of_month": day_of_month,
        "start_time": start_hm,
        "end_time": end_hm,
        "duration_minutes": duration,
        "location_name": location,
        "flexibility": flexibility,
        "occurrences": count,
        "confidence": confidence,
        "anchor_date": anchor_date.isoformat(),
        "evidence": evidence,
    }


def _detect_patterns(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_title: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_title[record["canon"]].append(record)

    patterns: list[dict[str, Any]] = []
    covered_titles: set[str] = set()
    for canon, title_records in by_title.items():
        if len(_unique_by_date(title_records)) < 2:
            continue
        by_weekday: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for record in title_records:
            by_weekday[record["weekday"]].append(record)
        title_patterns: list[dict[str, Any]] = []
        for weekday, weekday_records in by_weekday.items():
            for cluster in _time_clusters(weekday_records):
                by_date = _unique_by_date(cluster)
                if len(by_date) < 2:
                    continue
                dates = sorted(by_date)
                deltas = [(b - a).days for a, b in zip(dates, dates[1:])]
                if not deltas:
                    continue
                min_gap = min(deltas)
                if min_gap <= 10:
                    kind, step = "weekly", 7
                elif 11 <= min_gap <= 17:
                    kind, step = "biweekly", 14
                else:
                    continue
                if not all(
                    abs(delta - step * round(delta / step)) <= 3 for delta in deltas
                ):
                    continue
                pattern = _build_pattern(
                    kind,
                    list(by_date.values()),
                    weekday=weekday,
                    day_of_month=None,
                    anchor_date=dates[-1],
                )
                if pattern is not None:
                    title_patterns.append(pattern)
        if title_patterns:
            # Keep distinct weekly/biweekly days (e.g. Tue/Thu gym) but drop
            # near-duplicate clusters for the same weekday.
            seen_wd: set[tuple[int, str]] = set()
            for pattern in sorted(
                title_patterns,
                key=lambda item: (-item["occurrences"], -item["confidence"]),
            ):
                marker = (int(pattern.get("weekday_index") or 0), pattern["start_time"])
                if marker in seen_wd:
                    continue
                seen_wd.add(marker)
                patterns.append(pattern)
            covered_titles.add(canon)
            continue

        # Monthly / month-cadence patterns (weekday changes across months).
        for cluster in _time_clusters(title_records):
            by_date = _unique_by_date(cluster)
            if len(by_date) < 2:
                continue
            dates = sorted(by_date)
            deltas = [(b - a).days for a, b in zip(dates, dates[1:])]
            if not deltas or not all(24 <= delta <= 36 for delta in deltas):
                continue
            day_of_month = _median_int([d.day for d in dates], dates[-1].day)
            pattern = _build_pattern(
                "monthly",
                list(by_date.values()),
                weekday=None,
                day_of_month=max(1, min(31, day_of_month)),
                anchor_date=dates[-1],
            )
            if pattern is not None:
                patterns.append(pattern)
                covered_titles.add(canon)
                break

    patterns.sort(key=lambda item: (-item["confidence"], -item["occurrences"], item["title"]))
    return patterns


def _matches_pattern(block: dict[str, Any], pattern: dict[str, Any]) -> bool:
    if str(block.get("flexibility") or "").upper() == "TRAVEL":
        return False
    if str(block.get("status") or "").upper() == "CANCELED":
        return False
    if canonical_title(block.get("title")) != pattern["canonical_title"]:
        return False
    start = _parse_dt(block.get("start_time"))
    if start is None:
        return False
    return abs(start.hour * 60 + start.minute - _minutes_from_hm(pattern["start_time"])) <= _TIME_TOLERANCE_MIN


def _block_range(block: dict[str, Any]) -> tuple[int, int] | None:
    start = _parse_dt(block.get("start_time"))
    end = _parse_dt(block.get("end_time"))
    if start is None:
        return None
    start_min = start.hour * 60 + start.minute
    if end is None or end <= start:
        end_min = min(23 * 60 + 59, start_min + 60)
    else:
        end_min = end.hour * 60 + end.minute
        if end.date() > start.date():
            end_min = 23 * 60 + 59
    return start_min, end_min


def upcoming_occurrences(
    pattern: dict[str, Any],
    blocks: list[dict[str, Any]],
    *,
    today: date,
    now_minute: int = 0,
    limit: int | None = None,
    horizon_days: int | None = None,
) -> list[dict[str, Any]]:
    """Return not-yet-scheduled future occurrences, skipping conflicts."""
    kind = str(pattern.get("kind") or "weekly")
    if limit is None:
        limit = 4 if kind == "weekly" else (3 if kind == "biweekly" else 2)
    if horizon_days is None:
        horizon_days = 56 if kind == "weekly" else (84 if kind == "biweekly" else 120)
    try:
        anchor = date.fromisoformat(str(pattern.get("anchor_date") or "")[:10])
    except ValueError:
        anchor = today
    start_min = _minutes_from_hm(str(pattern.get("start_time") or "09:00"))
    end_min = start_min + int(pattern.get("duration_minutes") or 60)
    set_time_end = min(23 * 60 + 59, end_min)

    by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        if str(block.get("flexibility") or "").upper() == "TRAVEL":
            continue
        if str(block.get("status") or "").upper() == "CANCELED":
            continue
        block_date = str(block.get("date") or str(block.get("start_time") or "")[:10])[:10]
        if block_date:
            by_date[block_date].append(block)

    proposals: list[dict[str, Any]] = []
    conflicts = 0
    weekday = pattern.get("weekday_index")
    day_of_month = pattern.get("day_of_month")
    for delta_days in range(0, horizon_days + 1):
        if len(proposals) >= limit:
            break
        candidate = today + timedelta(days=delta_days)
        if kind in {"weekly", "biweekly"}:
            if weekday is None or candidate.weekday() != int(weekday):
                continue
            if kind == "biweekly" and ((candidate - anchor).days % 14) != 0:
                continue
        else:  # monthly
            target_day = min(int(day_of_month or anchor.day), _days_in_month(candidate.year, candidate.month))
            if candidate.day != target_day:
                continue
            months_apart = (candidate.year - anchor.year) * 12 + (candidate.month - anchor.month)
            if months_apart < 0:
                continue
        if candidate == today and start_min <= now_minute + 10:
            continue
        date_s = candidate.isoformat()
        day_blocks = by_date.get(date_s, [])
        if any(_matches_pattern(b, pattern) for b in day_blocks):
            continue
        conflict = False
        for block in day_blocks:
            rng = _block_range(block)
            if rng is None:
                continue
            if start_min < rng[1] and set_time_end > rng[0]:
                conflict = True
                break
        if conflict:
            conflicts += 1
            continue
        proposals.append(
            {
                "date": date_s,
                "weekday": _WEEKDAY_KO[candidate.weekday()],
                "start_time": f"{date_s}T{pattern.get('start_time')}:00",
                "end_time": f"{date_s}T{_fmt_hm(set_time_end)}:00",
                "location_name": pattern.get("location_name") or "장소 미정",
            }
        )
    if conflicts:
        for item in proposals:
            item["skipped_conflicts"] = conflicts
    return proposals


def _days_in_month(year: int, month: int) -> int:
    if month == 12:
        return 31
    return (date(year, month + 1, 1) - date(year, month, 1)).days


def _build_insights(records: list[dict[str, Any]], patterns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    insights: list[dict[str, Any]] = []
    if not records:
        return insights
    weekday_counts = Counter(r["weekday"] for r in records)
    top_weekdays = [wd for wd, count in weekday_counts.most_common(2) if count >= 2]
    if top_weekdays:
        labels = "·".join(_WEEKDAY_KO[wd] for wd in sorted(top_weekdays))
        detail = f"{labels}요일에 일정이 몰려 있어요 ({weekday_counts.most_common(1)[0][1]}건)"
        insights.append({"kind": "weekdays", "title": "바쁜 요일", "detail": detail})

    def period(hour: int) -> str:
        if hour < 12:
            return "오전"
        if hour < 18:
            return "오후"
        return "저녁"

    period_counts = Counter(period(r["start_min"] // 60) for r in records)
    if period_counts:
        top_period, top_count = period_counts.most_common(1)[0]
        if top_count >= 2:
            insights.append(
                {
                    "kind": "time_of_day",
                    "title": "선호 시간대",
                    "detail": f"{top_period} 시간대 일정이 많아요 ({top_count}건)",
                }
            )

    hour_buckets = Counter((r["start_min"] // 60) // 2 * 2 for r in records)
    if hour_buckets:
        bucket, count = hour_buckets.most_common(1)[0]
        if count >= 2:
            insights.append(
                {
                    "kind": "peak_hour",
                    "title": "자주 잡는 시각",
                    "detail": f"{bucket:02d}~{bucket + 2:02d}시 사이에 일정이 잦아요 ({count}건)",
                }
            )

    locations = Counter(r["location"] for r in records if r["location"])
    frequent = [name for name, count in locations.most_common(2) if count >= 2]
    if frequent:
        insights.append(
            {
                "kind": "locations",
                "title": "자주 가는 장소",
                "detail": ", ".join(frequent),
            }
        )

    if patterns:
        insights.insert(
            0,
            {
                "kind": "habits",
                "title": "반복 습관",
                "detail": f"{len(patterns)}개의 반복 패턴을 찾았어요",
            },
        )
    return insights


def detect_habits(
    blocks: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    dismissed_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Detect habits and return patterns, insights, and missing occurrences."""
    current = (now or datetime.now()).replace(tzinfo=None, microsecond=0)
    today = current.date()
    now_minute = current.hour * 60 + current.minute
    records = _collect_records(blocks, today)
    patterns = _detect_patterns(records)
    dismissed = dismissed_ids or set()
    result_patterns: list[dict[str, Any]] = []
    for pattern in patterns:
        if pattern["pattern_id"] in dismissed:
            continue
        proposal_list = upcoming_occurrences(
            pattern,
            blocks,
            today=today,
            now_minute=now_minute,
        )
        pattern["upcoming"] = proposal_list
        result_patterns.append(pattern)
    return {
        "patterns": result_patterns,
        "insights": _build_insights(records, result_patterns),
        "count": len(result_patterns),
        "generated_at": current.strftime("%Y-%m-%dT%H:%M:%S"),
    }
