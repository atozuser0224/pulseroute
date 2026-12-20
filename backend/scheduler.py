"""Deterministic schedule rebalancing for PulseRoute."""

from __future__ import annotations

import copy
from datetime import date, datetime, time, timedelta
from typing import Any

from backend import routing

_ISO_FORMAT = "%Y-%m-%dT%H:%M:%S"


def _parse_dt(value: str) -> datetime:
    s = str(value or "").strip()
    if "T" not in s and ":" in s:
        hh, mm = s.split(":")[:2]
        s = f"{datetime.now().strftime('%Y-%m-%d')}T{hh.zfill(2)}:{mm[:2].zfill(2)}:00"
    return datetime.fromisoformat(s)


def _format_dt(value: datetime) -> str:
    return value.strftime(_ISO_FORMAT)


def _now_iso() -> str:
    return datetime.now().strftime(_ISO_FORMAT)


def _ceil_to_minutes(value: datetime, step: int) -> datetime:
    """Round a datetime up to the next multiple of `step` minutes."""
    rounded = value.replace(second=0, microsecond=0)
    if value.second or value.microsecond:
        rounded += timedelta(minutes=1)
    remainder = (rounded.hour * 60 + rounded.minute) % step
    if remainder:
        rounded += timedelta(minutes=step - remainder)
    return rounded


def _block_date(block: dict[str, Any]) -> date:
    raw = str(block.get("date") or "").strip()
    if raw:
        try:
            return datetime.fromisoformat(raw).date()
        except ValueError:
            pass
    return _parse_dt(block["start_time"]).date()


def _is_linked_travel(block: dict[str, Any], target_id: str, target_start: datetime) -> bool:
    if block.get("flexibility") != "TRAVEL":
        return False
    if block.get("id") == f"blk_travel_{target_id}":
        return True
    try:
        start = _parse_dt(block["start_time"])
        end = _parse_dt(block["end_time"])
    except (KeyError, ValueError):
        return False
    return end <= target_start and start >= target_start - timedelta(hours=4)


def _pick_previous_block(
    blocks: list[dict[str, Any]],
    target_id: str,
    requested_start: datetime,
) -> dict[str, Any] | None:
    candidates = [
        block
        for block in blocks
        if block.get("id") != target_id
        and block.get("flexibility") != "TRAVEL"
        and _parse_dt(block["start_time"]) < requested_start
    ]
    if not candidates:
        return None

    hard = [block for block in candidates if block.get("flexibility") == "HARD"]
    pool = hard or candidates

    ending_before = [block for block in pool if _parse_dt(block["end_time"]) <= requested_start]
    if ending_before:
        return max(ending_before, key=lambda block: _parse_dt(block["end_time"]))

    return min(
        pool,
        key=lambda block: abs(
            (_parse_dt(block["start_time"]) - requested_start).total_seconds()
        ),
    )


def _set_times(block: dict[str, Any], start: datetime, end: datetime) -> None:
    block["start_time"] = _format_dt(start)
    block["end_time"] = _format_dt(end)
    block["date"] = start.strftime("%Y-%m-%d")
    block["updated_at"] = _now_iso()


def _sort_key(block: dict[str, Any]) -> tuple[datetime, int, str]:
    return (
        _parse_dt(block["start_time"]),
        0 if block.get("flexibility") == "TRAVEL" else 1,
        str(block.get("id", "")),
    )


def _same_location(a: str | None, b: str | None) -> bool:
    left = str(a or "").strip()
    right = str(b or "").strip()
    if not left or not right:
        return True
    if left == right:
        return True
    resolved_left = routing.resolve_location_name(left)
    resolved_right = routing.resolve_location_name(right)
    return bool(resolved_left and resolved_right and resolved_left == resolved_right)


def _stamp_legs(legs: list[dict[str, Any]], start_dt: datetime) -> list[dict[str, Any]]:
    stamped: list[dict[str, Any]] = []
    for raw in legs or []:
        leg = copy.deepcopy(raw)
        offset = int(leg.get("offset_minutes") or 0)
        minutes = int(leg.get("minutes") or 0)
        leg_start = start_dt + timedelta(minutes=offset)
        leg_end = leg_start + timedelta(minutes=minutes)
        leg["start_at"] = _format_dt(leg_start)
        leg["end_at"] = _format_dt(leg_end)
        stamped.append(leg)
    return stamped


def _taxi_legs(
    origin: str,
    destination: str,
    minutes: int,
    fare: int,
) -> list[dict[str, Any]]:
    detail = f"약 {fare:,}원 · {minutes}분" if fare > 0 else f"{minutes}분"
    return [
        {
            "type": "taxi",
            "label": "택시",
            "line": "택시",
            "from": origin,
            "to": destination,
            "minutes": minutes,
            "offset_minutes": 0,
            "detail": detail,
        }
    ]


def _build_travel_plan(
    prev_block: dict[str, Any],
    next_block: dict[str, Any],
    start_dt: datetime,
    end_dt: datetime,
    preferred_mode: str = "TRANSIT",
    buffer_minutes: int = 10,
) -> tuple[dict[str, Any], str] | None:
    origin = str(prev_block.get("location_name") or "").strip()
    destination = str(next_block.get("location_name") or "").strip()
    if _same_location(origin, destination):
        return None
    prev_end = _parse_dt(prev_block["end_time"])
    next_start = _parse_dt(next_block["start_time"])
    gap = max(0, int((next_start - prev_end).total_seconds() // 60))

    base = routing.design_travel_plan(
        origin,
        destination,
        depart_dt=prev_end,
        arrive_by=next_start,
        buffer_minutes=int(buffer_minutes or 0),
    )
    if not base:
        return None

    preferred = routing.normalize_mode(preferred_mode)
    base_mode = str(base.get("mode") or "TRANSIT")
    transit_total = max(1, int(base.get("total_minutes") or 1))
    taxi_total = max(1, int(base.get("taxi_minutes") or transit_total))
    taxi_fare = int(base.get("taxi_fare") or 0)

    if base_mode == "WALK":
        mode = "WALK"
        move_minutes = transit_total
    elif preferred == "TAXI":
        if gap >= transit_total + max(int(buffer_minutes), 3):
            mode = "TRANSIT"
            move_minutes = transit_total
        elif gap >= taxi_total + 2:
            mode = "TAXI"
            move_minutes = taxi_total
        elif gap >= transit_total:
            mode = "TRANSIT"
            move_minutes = transit_total
        elif taxi_total <= transit_total + 5:
            mode = "TAXI"
            move_minutes = taxi_total
        else:
            mode = "TRANSIT"
            move_minutes = transit_total
    elif gap >= transit_total:
        mode = "TRANSIT"
        move_minutes = transit_total
    elif gap >= taxi_total + 2:
        mode = "TAXI"
        move_minutes = taxi_total
    else:
        mode = "TRANSIT"
        move_minutes = transit_total

    use_base_times = bool(
        mode == base_mode
        and base.get("source") == "naver_transit"
        and base.get("start_at")
        and base.get("end_at")
    )
    if use_base_times:
        planned_start = _parse_dt(str(base.get("start_at")))
        planned_end = _parse_dt(str(base.get("end_at")))
        if planned_start < prev_end:
            planned_start = prev_end
        actual_minutes = max(
            1,
            int(round((planned_end - planned_start).total_seconds() / 60.0)),
        )
        move_minutes = transit_total if mode == "TRANSIT" else actual_minutes
        tight = planned_end > next_start
        applied_buffer = max(0, int((next_start - planned_end).total_seconds() // 60)) if not tight else 0
        legs = copy.deepcopy(base.get("legs") or [])
        summary = str(base.get("summary") or "")
    else:
        slack = gap - move_minutes
        if slack >= 0:
            applied_buffer = min(max(int(buffer_minutes), 0), max(0, slack - 3)) if slack > 3 else 0
            planned_start = next_start - timedelta(minutes=move_minutes + applied_buffer)
            if planned_start < prev_end:
                planned_start = prev_end
            planned_start = planned_start.replace(second=0, microsecond=0)
            tight = False
        else:
            applied_buffer = 0
            planned_start = prev_end
            tight = slack < 0

        planned_end = planned_start + timedelta(minutes=move_minutes)
        if mode == "TAXI":
            legs = _stamp_legs(_taxi_legs(base.get("origin") or origin, base.get("destination") or destination, taxi_total, taxi_fare), planned_start)
            summary = f"택시 {taxi_total}분"
        else:
            legs = _stamp_legs(base.get("legs") or [], planned_start)
            summary = str(base.get("summary") or "")

    plan = {
        **base,
        "mode": mode,
        "auto": True,
        "is_tight": tight,
        "gap_minutes": gap,
        "buffer_minutes": applied_buffer,
        "start_at": _format_dt(planned_start),
        "end_at": _format_dt(planned_end),
        "total_minutes": move_minutes,
        "summary": summary,
        "legs": legs,
        "bus_summary": str(base.get("summary") or "") if base_mode == "TRANSIT" else "",
        "bus_total_minutes": transit_total if base_mode == "TRANSIT" else 0,
        "bus_primary_line": str(base.get("primary_line") or ""),
        "bus_alternative": (
            copy.deepcopy({**base, "auto": False})
            if mode == "TAXI" and base_mode == "TRANSIT" and base.get("legs")
            else None
        ),
    }
    return plan, ("TENTATIVE" if tight else "CONFIRMED")


def _is_auto_travel(block: dict[str, Any]) -> bool:
    if block.get("flexibility") != "TRAVEL":
        return False
    if str(block.get("id") or "").startswith("blk_travel_"):
        return True
    return bool((block.get("travel_plan") or {}).get("auto"))


def auto_plan_day_travel(
    blocks: list[dict[str, Any]],
    day: str | None = None,
    preferred_mode: str = "TRANSIT",
    buffer_minutes: int = 10,
) -> list[dict[str, Any]]:
    """Rebuild automatic TRAVEL blocks (with walk/wait/bus legs) between events."""
    all_blocks = copy.deepcopy(blocks or [])
    days = [day] if day else sorted({str(b.get("date") or "") for b in all_blocks if b.get("date")})

    result: list[dict[str, Any]] = [
        b for b in all_blocks if b.get("date") not in days or not _is_auto_travel(b)
    ]

    for target_day in days:
        day_blocks = [b for b in all_blocks if b.get("date") == target_day]
        events = sorted(
            [
                b
                for b in day_blocks
                if b.get("flexibility") != "TRAVEL"
                and b.get("status") != "CANCELED"
                and b.get("start_time")
                and b.get("end_time")
            ],
            key=lambda b: _parse_dt(b["start_time"]),
        )
        manual_travels = [
            b
            for b in day_blocks
            if b.get("flexibility") == "TRAVEL" and not _is_auto_travel(b)
        ]

        for prev_block, next_block in zip(events, events[1:]):
            prev_end = _parse_dt(prev_block["end_time"])
            next_start = _parse_dt(next_block["start_time"])
            if next_start <= prev_end:
                continue
            origin = str(prev_block.get("location_name") or "").strip()
            destination = str(next_block.get("location_name") or "").strip()
            if _same_location(origin, destination):
                continue
            if any(
                _parse_dt(t["end_time"]) >= prev_end - timedelta(minutes=1)
                and _parse_dt(t["start_time"]) <= next_start + timedelta(minutes=1)
                and (
                    destination in str(t.get("location_name") or "")
                    or destination in str(t.get("title") or "")
                )
                for t in manual_travels
            ):
                continue

            plan_start = prev_end
            built = _build_travel_plan(
                prev_block,
                next_block,
                plan_start,
                next_start,
                preferred_mode=preferred_mode,
                buffer_minutes=buffer_minutes,
            )
            if built is None:
                continue
            plan, status = built
            start_dt = _parse_dt(str(plan.get("start_at") or _format_dt(plan_start)))
            end_dt = _parse_dt(str(plan.get("end_at") or _format_dt(next_start)))
            travel_block = {
                "id": f"blk_travel_{next_block['id']}",
                "date": target_day,
                "title": f"이동: {origin} → {destination}",
                "start_time": _format_dt(start_dt),
                "end_time": _format_dt(end_dt),
                "flexibility": "TRAVEL",
                "location_name": f"{origin} → {destination}",
                "lat": float(next_block.get("lat") or prev_block.get("lat") or 0.0),
                "lng": float(next_block.get("lng") or prev_block.get("lng") or 0.0),
                "status": status,
                "related_room": "",
                "travel_plan": plan,
                "updated_at": _now_iso(),
            }
            result.append(travel_block)

    return sorted(result, key=_sort_key)


def simulate_reschedule(
    schedule_blocks: list[dict],
    target_event_id: str,
    new_start: str,
    new_end: str,
    new_location: str,
    travel_minutes: int,
    buffer_minutes: int,
    protect_workout_same_day: bool = True,
    transport_mode: str = "TRANSIT",
    fixed_workout_time: bool = False,
) -> dict:
    """Rebalance a day around a moved event without mutating the caller's blocks."""
    before_blocks: list[dict[str, Any]] = copy.deepcopy(schedule_blocks or [])
    blocks: list[dict[str, Any]] = copy.deepcopy(schedule_blocks or [])
    blocks.sort(key=_sort_key)

    target = next(
        (block for block in blocks if block.get("id") == target_event_id),
        None,
    )
    if target is None:
        raise ValueError(f"Unknown target_event_id: {target_event_id}")

    target_start = _parse_dt(target["start_time"])
    target_end = _parse_dt(target["end_time"])
    target_dur = target_end - target_start

    requested_start = _parse_dt(new_start) if new_start else target_start
    if new_start and new_end:
        supplied_dur = _parse_dt(new_end) - requested_start
        new_dur = supplied_dur if supplied_dur.total_seconds() >= 0 else target_dur
    else:
        new_dur = target_dur

    buffer_minutes = max(int(buffer_minutes), 0)
    travel_minutes = max(int(travel_minutes), 0)

    prev_block = _pick_previous_block(blocks, target_event_id, requested_start)

    earliest_arrival: datetime | None = None
    prev_end: datetime | None = None
    prev_loc = ""
    if prev_block is not None:
        prev_end = _parse_dt(prev_block["end_time"])
        prev_loc = str(prev_block.get("location_name", "")).strip()
        earliest_arrival = prev_end + timedelta(minutes=travel_minutes + buffer_minutes)

    if earliest_arrival is not None and earliest_arrival > requested_start:
        adjusted_start = _ceil_to_minutes(earliest_arrival, 10)
        target_status = "DELAYED"
    else:
        adjusted_start = requested_start
        target_status = "CONFIRMED"
    adjusted_end = adjusted_start + new_dur

    # Drop stale travel blocks that belong to this target before rebuilding them.
    working: list[dict[str, Any]] = []
    for block in blocks:
        if block.get("id") == target_event_id:
            working.append(block)
        elif _is_linked_travel(block, target_event_id, target_start):
            continue
        else:
            working.append(block)

    updated_coord = routing.get_location_coord(new_location)
    target["start_time"] = _format_dt(adjusted_start)
    target["end_time"] = _format_dt(adjusted_end)
    target["date"] = adjusted_start.strftime("%Y-%m-%d")
    target["location_name"] = new_location
    target["status"] = target_status
    target["updated_at"] = _now_iso()
    if updated_coord is not None:
        target["lat"] = float(updated_coord[0])
        target["lng"] = float(updated_coord[1])

    travel_block: dict[str, Any] | None = None
    if prev_block is not None and prev_end is not None:
        if earliest_arrival is not None and earliest_arrival > requested_start:
            travel_start = prev_end
        else:
            travel_start = max(
                prev_end,
                adjusted_start - timedelta(minutes=buffer_minutes + travel_minutes),
            )
        travel_end = travel_start + timedelta(minutes=travel_minutes)
        base_plan = routing.design_travel_plan(
            prev_loc,
            new_location,
            depart_dt=travel_start,
            arrive_by=adjusted_start,
            buffer_minutes=buffer_minutes,
        )
        travel_plan: dict[str, Any] = {}
        if base_plan:
            use_base_times = bool(
                base_plan.get("source") == "naver_transit"
                and base_plan.get("start_at")
                and base_plan.get("end_at")
            )
            if use_base_times:
                plan_start_dt = _parse_dt(str(base_plan.get("start_at")))
                plan_end_dt = _parse_dt(str(base_plan.get("end_at")))
                if plan_start_dt < prev_end:
                    plan_start_dt = prev_end
                travel_start = plan_start_dt
                travel_end = plan_end_dt
                plan_total = max(
                    1,
                    int(
                        base_plan.get("total_minutes")
                        or round((plan_end_dt - plan_start_dt).total_seconds() / 60.0)
                    ),
                )
                travel_plan = {
                    **base_plan,
                    "auto": True,
                    "mode": base_plan.get("mode") or "TRANSIT",
                    "start_at": _format_dt(travel_start),
                    "end_at": _format_dt(travel_end),
                    "total_minutes": plan_total,
                    "legs": copy.deepcopy(base_plan.get("legs") or []),
                    "bus_summary": base_plan.get("summary") or "",
                    "bus_total_minutes": int(base_plan.get("total_minutes") or plan_total),
                    "bus_primary_line": base_plan.get("primary_line") or "",
                }
            else:
                stamped_legs = _stamp_legs(base_plan.get("legs") or [], travel_start)
                plan_total = sum(int(leg.get("minutes") or 0) for leg in stamped_legs) or travel_minutes
                travel_plan = {
                    **base_plan,
                    "auto": True,
                    "mode": base_plan.get("mode") or "TRANSIT",
                    "start_at": _format_dt(travel_start),
                    "end_at": _format_dt(travel_start + timedelta(minutes=plan_total)),
                    "total_minutes": plan_total,
                    "legs": stamped_legs,
                    "bus_summary": base_plan.get("summary") or "",
                    "bus_total_minutes": int(base_plan.get("total_minutes") or plan_total),
                    "bus_primary_line": base_plan.get("primary_line") or "",
                }
        travel_block = {
            "id": f"blk_travel_{target_event_id}",
            "date": travel_start.strftime("%Y-%m-%d"),
            "title": f"이동: {prev_loc} → {new_location}",
            "start_time": _format_dt(travel_start),
            "end_time": _format_dt(travel_end),
            "flexibility": "TRAVEL",
            "location_name": f"{prev_loc} → {new_location}",
            "lat": float(prev_block.get("lat", 0.0) or 0.0),
            "lng": float(prev_block.get("lng", 0.0) or 0.0),
            "status": "TENTATIVE",
            "related_room": str(target.get("related_room", "")),
            "travel_plan": travel_plan,
            "updated_at": _now_iso(),
        }
        working.append(travel_block)

    hard_conflict = False
    soft_fixed_conflict = False
    shifted_blocks: list[dict[str, Any]] = []

    for block in working:
        if block.get("id") in {target_event_id, f"blk_travel_{target_event_id}"}:
            continue
        if block.get("flexibility") == "TRAVEL":
            continue

        block_start = _parse_dt(block["start_time"])
        if block_start <= target_start:
            continue

        next_route = routing.calculate_naver_route(
            new_location,
            str(block.get("location_name", "")),
            transport_mode,
        )
        next_travel = int(next_route.get("duration_minutes", 0) or 0)
        required_start = adjusted_end + timedelta(minutes=next_travel + buffer_minutes)

        if required_start <= block_start:
            continue

        if block.get("flexibility") == "HARD":
            hard_conflict = True
            continue

        if block.get("flexibility") == "SOFT":
            if fixed_workout_time:
                soft_fixed_conflict = True
                continue

            block_dur = _parse_dt(block["end_time"]) - block_start
            new_block_start = _ceil_to_minutes(required_start, 5)
            new_block_end = new_block_start + block_dur

            block_day = _block_date(block)
            if protect_workout_same_day and (
                new_block_start.date() != block_day or new_block_end.date() != block_day
            ):
                day_end = datetime.combine(block_day, time(23, 59))
                new_block_start = day_end - block_dur
                if new_block_start < block_start:
                    new_block_start = block_start
                new_block_end = new_block_start + block_dur

            old_start_iso = block["start_time"]
            old_end_iso = block["end_time"]
            _set_times(block, new_block_start, new_block_end)
            shifted_blocks.append(
                {
                    "id": block.get("id", ""),
                    "title": block.get("title", ""),
                    "old_start": old_start_iso,
                    "old_end": old_end_iso,
                    "new_start": block["start_time"],
                    "new_end": block["end_time"],
                }
            )

    after_blocks = sorted(working, key=_sort_key)

    delay_minutes = int((adjusted_start - requested_start).total_seconds() // 60)
    delay_minutes = max(delay_minutes, 0)

    summary_parts: list[str] = []
    requested_hm = requested_start.strftime("%H:%M")
    adjusted_hm = adjusted_start.strftime("%H:%M")
    target_title = str(target.get("title", "")).strip() or target_event_id
    if target_status == "DELAYED" and earliest_arrival is not None:
        summary_parts.append(
            f"{target_title} 일정이 도착 가능 시각({earliest_arrival.strftime('%H:%M')})에 맞춰 "
            f"{requested_hm} → {adjusted_hm}로 {delay_minutes}분 조정되었습니다."
        )
    else:
        summary_parts.append(f"{target_title} 일정이 {adjusted_hm}에 정시 도착 가능해 유지됩니다.")

    if travel_block is not None:
        bus_summary = str((travel_block.get("travel_plan") or {}).get("summary") or "")
        bus_note = f" ({bus_summary})" if bus_summary else ""
        summary_parts.append(
            f"{prev_loc} → {new_location} 이동({travel_minutes}분){bus_note}을 "
            f"{travel_block['start_time'][11:16]}~{travel_block['end_time'][11:16]}에 배치했습니다."
        )
    for shifted in shifted_blocks:
        summary_parts.append(
            f"{shifted['title']} 일정은 이동 시간 확보를 위해 "
            f"{shifted['old_start'][11:16]} → {shifted['new_start'][11:16]}로 옮겼습니다."
        )
    if hard_conflict:
        summary_parts.append("꼭 지켜야 하는 일정과 시간이 겹쳐 확인이 필요해요.")
    if soft_fixed_conflict:
        summary_parts.append("고정된 운동 시간과 이동 시간이 겹칩니다.")

    return {
        "before_blocks": before_blocks,
        "after_blocks": after_blocks,
        "diff_summary": " ".join(summary_parts),
        "delay_minutes": delay_minutes,
        "hard_conflict": hard_conflict,
        "soft_fixed_conflict": soft_fixed_conflict,
        "adjusted_start": _format_dt(adjusted_start),
        "adjusted_end": _format_dt(adjusted_end),
        "shifted_blocks": shifted_blocks,
    }
