"""Deterministic schedule-adherence evaluation for PulseRoute.

Pure helpers that compare the user's current location and travel ETA against
upcoming/ongoing/ended schedule blocks. No LLM or network calls are made here;
routing delegates to `backend.routing`, which stays deterministic in mock mode.
"""

from __future__ import annotations

import copy
import math
from datetime import datetime, timedelta
from typing import Any

from backend import routing, scheduler

ARRIVAL_RADIUS_M = 250.0
FRESH_LOCATION_MINUTES = 30.0
DEFAULT_HORIZON_HOURS = 4.0
ENDED_LOOKBACK_MINUTES = 60.0

_SKIPPED_FLEXIBILITY = "TRAVEL"
_INACTIVE_STATUSES = {"CANCELED", "COMPLETED"}
_ACTION_STATUSES = {"AT_RISK", "LATE"}


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two coordinates in meters."""
    radius = 6371000.0
    p1 = math.radians(float(lat1))
    p2 = math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lng2) - float(lng1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def _coord(obj: Any) -> tuple[float, float] | None:
    if not isinstance(obj, dict):
        return None
    raw_lat = obj.get("lat")
    raw_lng = obj.get("lng")
    if raw_lat is None or raw_lng is None:
        return None
    if isinstance(raw_lat, bool) or isinstance(raw_lng, bool):
        return None
    try:
        lat = float(raw_lat)
        lng = float(raw_lng)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(lat) or not math.isfinite(lng):
        return None
    return lat, lng


def _nonzero_coord(obj: Any) -> tuple[float, float] | None:
    coord = _coord(obj)
    if coord is None:
        return None
    lat, lng = coord
    if lat == 0.0 and lng == 0.0:
        return None
    return coord


def location_age_minutes(location: dict[str, Any] | None, now: datetime) -> float | None:
    """Minutes since `location["updated_at"]`, tolerating ISO `Z` suffix."""
    if not isinstance(location, dict):
        return None
    raw = str(location.get("updated_at") or "").strip()
    if not raw:
        return None
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.fromisoformat(raw[:19])
        except ValueError:
            parsed = None
    if parsed is None:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    now_naive = now.replace(tzinfo=None) if now.tzinfo is not None else now
    return (now_naive - parsed).total_seconds() / 60.0


def is_location_fresh(
    location: dict[str, Any] | None,
    now: datetime,
    max_age_minutes: float = FRESH_LOCATION_MINUTES,
) -> bool:
    """True only when `updated_at` exists, parses, and is within the age limit."""
    age = location_age_minutes(location, now)
    if age is None:
        return False
    return age <= max_age_minutes


def _label_match(block: dict[str, Any], location: dict[str, Any] | None) -> bool:
    block_name = str(block.get("location_name") or "").strip()
    loc_name = str((location or {}).get("label") or "").strip()
    if not block_name or not loc_name:
        return False
    return scheduler._same_location(block_name, loc_name)


def _distance_m(block: dict[str, Any], location: dict[str, Any] | None) -> float | None:
    block_coord = _nonzero_coord(block)
    loc_coord = _nonzero_coord(location)
    if block_coord is not None and loc_coord is not None:
        return haversine_m(block_coord[0], block_coord[1], loc_coord[0], loc_coord[1])
    if _label_match(block, location):
        return 0.0
    return None


def _at_destination(
    block: dict[str, Any],
    location: dict[str, Any] | None,
    radius_m: float,
) -> tuple[bool, float | None]:
    distance = _distance_m(block, location)
    if distance is None:
        return False, None
    return distance <= radius_m, distance


def is_at_destination(
    block: dict[str, Any],
    location: dict[str, Any] | None,
) -> bool:
    """Coordinate proximity first, known-label fallback only when coords are absent."""
    at_dest, _ = _at_destination(block, location, ARRIVAL_RADIUS_M)
    return at_dest


def _phase_for(start_dt: datetime, end_dt: datetime, now: datetime) -> str:
    if now < start_dt:
        return "before"
    if now < end_dt:
        return "ongoing"
    return "ended"


def _finding(
    block: dict[str, Any],
    *,
    status: str,
    phase: str,
    minutes_until_start: float | None,
    at_destination: bool = False,
    location_fresh: bool = False,
    distance_m: float | None = None,
    origin_label: str = "",
    destination: str = "",
    eta: str | None = None,
    eta_minutes: int | None = None,
    delay_minutes: int = 0,
    plan: dict[str, Any] | None = None,
    needs_action: bool = False,
    can_auto_shift: bool = False,
    will_miss: bool = False,
    suggested_start: str | None = None,
    suggested_end: str | None = None,
    message: str = "",
) -> dict[str, Any]:
    return {
        "block_id": str(block.get("id") or ""),
        "title": str(block.get("title") or ""),
        "status": status,
        "phase": phase,
        "at_destination": at_destination,
        "location_fresh": location_fresh,
        "distance_m": distance_m,
        "origin_label": origin_label,
        "destination": destination,
        "eta": eta,
        "eta_minutes": eta_minutes,
        "delay_minutes": delay_minutes,
        "minutes_until_start": minutes_until_start,
        "plan": plan,
        "needs_action": needs_action,
        "can_auto_shift": can_auto_shift,
        "will_miss": will_miss,
        "suggested_start": suggested_start,
        "suggested_end": suggested_end,
        "message": message,
    }


def _travel_plan(
    block: dict[str, Any],
    origin_label: str,
    now: datetime,
    start_dt: datetime,
    profile: dict[str, Any],
) -> dict[str, Any] | None:
    now_str = scheduler._format_dt(now)
    preferred = routing.normalize_mode(profile.get("preferred_transport") or "TRANSIT")
    buffer_minutes = int(profile.get("buffer_minutes") or 10)
    pseudo_prev = {
        "location_name": origin_label,
        "start_time": now_str,
        "end_time": now_str,
    }
    built = scheduler._build_travel_plan(
        pseudo_prev,
        copy.deepcopy(block),
        now,
        start_dt,
        preferred_mode=preferred,
        buffer_minutes=buffer_minutes,
    )
    if built is None:
        return None
    plan, _plan_status = built
    return plan


def evaluate_event_adherence(
    block: dict[str, Any],
    blocks: list[dict[str, Any]],
    location: dict[str, Any] | None,
    now: datetime,
    profile: dict[str, Any] | None = None,
    arrival_radius_m: float = ARRIVAL_RADIUS_M,
    fresh_location_minutes: float = FRESH_LOCATION_MINUTES,
) -> dict[str, Any]:
    """Evaluate one schedule block against current location and ETA."""
    profile = profile or {}
    title = str(block.get("title") or "").strip() or "일정"
    flexibility = str(block.get("flexibility") or "").upper()
    block_status = str(block.get("status") or "").upper()
    destination = str(block.get("location_name") or "").strip()

    try:
        start_dt = scheduler._parse_dt(str(block.get("start_time") or ""))
        end_dt = scheduler._parse_dt(str(block.get("end_time") or ""))
    except Exception:
        start_dt = None
        end_dt = None

    phase = (
        _phase_for(start_dt, end_dt, now)
        if start_dt is not None and end_dt is not None
        else "before"
    )
    minutes_until_start = (
        round((start_dt - now).total_seconds() / 60.0, 1)
        if start_dt is not None
        else None
    )

    origin_label = str((location or {}).get("label") or "").strip() or "현재 위치"
    loc_coord = _coord(location)
    location_usable = loc_coord is not None and not (
        loc_coord[0] == 0.0 and loc_coord[1] == 0.0
    )

    if flexibility == _SKIPPED_FLEXIBILITY or block_status in _INACTIVE_STATUSES:
        at_dest, distance = _at_destination(block, location, arrival_radius_m) if location else (False, None)
        return _finding(
            block,
            status="SKIPPED",
            phase=phase,
            minutes_until_start=minutes_until_start,
            at_destination=at_dest,
            location_fresh=is_location_fresh(location, now, fresh_location_minutes),
            distance_m=distance,
            origin_label=origin_label,
            destination=destination,
            message=f"{title} 일정은 준수 확인 대상이 아니에요.",
        )

    if start_dt is None or end_dt is None or not location_usable or not destination:
        return _finding(
            block,
            status="UNKNOWN",
            phase=phase,
            minutes_until_start=minutes_until_start,
            origin_label=origin_label,
            destination=destination,
            message="현재 위치나 일정 장소 정보가 부족해 준수 여부를 확인할 수 없어요.",
        )

    at_dest, distance = _at_destination(block, location, arrival_radius_m)
    fresh = is_location_fresh(location, now, fresh_location_minutes)

    if not fresh:
        age = location_age_minutes(location, now)
        age_note = f" ({int(age)}분 전 위치)" if age is not None else ""
        return _finding(
            block,
            status="STALE_LOCATION",
            phase=phase,
            minutes_until_start=minutes_until_start,
            at_destination=at_dest,
            location_fresh=False,
            distance_m=distance,
            origin_label=origin_label,
            destination=destination,
            message=f"위치 정보가 오래되어 지금 상태를 확인할 수 없어요{age_note}.",
        )

    duration = end_dt - start_dt
    if duration.total_seconds() < 0:
        duration = timedelta(0)

    if phase == "ended":
        if at_dest:
            return _finding(
                block,
                status="ATTENDED",
                phase=phase,
                minutes_until_start=minutes_until_start,
                at_destination=True,
                location_fresh=True,
                distance_m=distance,
                origin_label=origin_label,
                destination=destination,
                eta=scheduler._format_dt(now),
                eta_minutes=0,
                message=f"{title} 장소에 도착했었어요.",
            )
        return _finding(
            block,
            status="MISSED",
            phase=phase,
            minutes_until_start=minutes_until_start,
            at_destination=False,
            location_fresh=True,
            distance_m=distance,
            origin_label=origin_label,
            destination=destination,
            needs_action=True,
            can_auto_shift=False,
            message=f"{title} 시간에 {destination}에 도착하지 못한 것 같아요.",
        )

    if at_dest:
        if phase == "before":
            return _finding(
                block,
                status="ARRIVED",
                phase=phase,
                minutes_until_start=minutes_until_start,
                at_destination=True,
                location_fresh=True,
                distance_m=distance,
                origin_label=origin_label,
                destination=destination,
                eta=scheduler._format_dt(now),
                eta_minutes=0,
                message=f"{title} 장소에 도착했어요.",
            )
        return _finding(
            block,
            status="ON_TRACK",
            phase=phase,
            minutes_until_start=minutes_until_start,
            at_destination=True,
            location_fresh=True,
            distance_m=distance,
            origin_label=origin_label,
            destination=destination,
            eta=scheduler._format_dt(now),
            eta_minutes=0,
            message=f"{title} 장소에 도착해 일정을 진행 중이에요.",
        )

    plan = _travel_plan(block, origin_label, now, start_dt, profile)
    if plan is None:
        return _finding(
            block,
            status="UNKNOWN",
            phase=phase,
            minutes_until_start=minutes_until_start,
            at_destination=False,
            location_fresh=True,
            distance_m=distance,
            origin_label=origin_label,
            destination=destination,
            message="현재 위치에서 약속 장소까지 경로를 계산하지 못했어요.",
        )
    eta_dt = scheduler._parse_dt(str(plan.get("end_at") or scheduler._format_dt(now)))
    plan["end_at"] = scheduler._format_dt(eta_dt)
    eta = plan["end_at"]
    eta_hm = eta_dt.strftime("%H:%M")
    eta_minutes = max(0, int(math.ceil((eta_dt - now).total_seconds() / 60.0)))
    summary = str(plan.get("summary") or "")
    start_hm = start_dt.strftime("%H:%M")
    suggested_start_dt = scheduler._ceil_to_minutes(eta_dt, 5)
    suggested_end_dt = suggested_start_dt + duration
    suggested_start = scheduler._format_dt(suggested_start_dt)
    suggested_end = scheduler._format_dt(suggested_end_dt)
    new_start_hm = suggested_start_dt.strftime("%H:%M")
    will_miss = eta_dt >= end_dt

    if phase == "before":
        if eta_dt <= start_dt:
            return _finding(
                block,
                status="ON_TRACK",
                phase=phase,
                minutes_until_start=minutes_until_start,
                at_destination=False,
                location_fresh=True,
                distance_m=distance,
                origin_label=origin_label,
                destination=destination,
                eta=eta,
                eta_minutes=eta_minutes,
                delay_minutes=0,
                plan=plan,
                needs_action=False,
                can_auto_shift=False,
                will_miss=False,
                message=f"시간에 맞춰 도착해요 ({eta_hm}, {summary})",
            )
        delay = max(1, int(math.ceil((eta_dt - start_dt).total_seconds() / 60.0)))
        can_shift = flexibility == "SOFT"
        if can_shift:
            message = (
                f"{title}에 {delay}분 늦을 것 같아 {new_start_hm}로 미루고 이동 시간을 다시 맞췄어요. "
                f"({eta_hm} 도착 예정, {summary})"
            )
        else:
            message = (
                f"{title}({start_hm})에 {delay}분 지각 예상 — {eta_hm} 도착 예정 ({summary}). "
                "일정은 유지하고 가장 빠른 동선으로 다시 맞췄어요."
            )
        return _finding(
            block,
            status="AT_RISK",
            phase=phase,
            minutes_until_start=minutes_until_start,
            at_destination=False,
            location_fresh=True,
            distance_m=distance,
            origin_label=origin_label,
            destination=destination,
            eta=eta,
            eta_minutes=eta_minutes,
            delay_minutes=delay,
            plan=plan,
            needs_action=True,
            can_auto_shift=can_shift,
            will_miss=will_miss,
            suggested_start=suggested_start,
            suggested_end=suggested_end,
            message=message,
        )

    delay = max(1, int(math.ceil((now - start_dt).total_seconds() / 60.0)))
    can_shift = flexibility == "SOFT"
    if can_shift:
        message = (
            f"{title}은 {start_hm}에 시작했는데 아직 도착 전이에요. {delay}분 지났고 "
            f"{new_start_hm}로 미루고 이동 시간을 다시 맞췄어요. ({eta_hm} 도착 예정, {summary})"
        )
    else:
        message = (
            f"{title}({start_hm})에 {delay}분 지각 중 — {eta_hm} 도착 예정 ({summary}). "
            "일정은 유지하고 가장 빠른 동선으로 다시 맞췄어요."
        )
    return _finding(
        block,
        status="LATE",
        phase=phase,
        minutes_until_start=minutes_until_start,
        at_destination=False,
        location_fresh=True,
        distance_m=distance,
        origin_label=origin_label,
        destination=destination,
        eta=eta,
        eta_minutes=eta_minutes,
        delay_minutes=delay,
        plan=plan,
        needs_action=True,
        can_auto_shift=can_shift,
        will_miss=will_miss,
        suggested_start=suggested_start,
        suggested_end=suggested_end,
        message=message,
    )


def evaluate_schedule_adherence(
    blocks: list[dict[str, Any]],
    location: dict[str, Any] | None,
    now: datetime,
    profile: dict[str, Any] | None = None,
    horizon_hours: float = DEFAULT_HORIZON_HOURS,
    include_ended_minutes: float = ENDED_LOOKBACK_MINUTES,
) -> list[dict[str, Any]]:
    """Evaluate active/upcoming/recent-ended non-TRAVEL blocks in the window."""
    horizon = now + timedelta(hours=horizon_hours)
    lookback = now - timedelta(minutes=include_ended_minutes)
    window: list[tuple[datetime, dict[str, Any]]] = []
    for block in blocks or []:
        if block.get("flexibility") == _SKIPPED_FLEXIBILITY:
            continue
        if str(block.get("status") or "").upper() in _INACTIVE_STATUSES:
            continue
        try:
            start_dt = scheduler._parse_dt(str(block.get("start_time") or ""))
            end_dt = scheduler._parse_dt(str(block.get("end_time") or ""))
        except Exception:
            continue
        if start_dt <= horizon and end_dt >= lookback:
            window.append((start_dt, block))
    window.sort(key=lambda item: item[0])
    return [
        evaluate_event_adherence(block, blocks, location, now, profile=profile)
        for _start_dt, block in window
    ]


def pick_adherence_target(findings: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer earliest actionable AT_RISK/LATE finding, else earliest upcoming."""
    for finding in findings:
        if finding.get("needs_action") and finding.get("status") in _ACTION_STATUSES:
            return finding
    for finding in findings:
        if finding.get("phase") == "before":
            return finding
    return None


def has_active_events(
    blocks: list[dict[str, Any]],
    now: datetime,
    horizon_hours: float = DEFAULT_HORIZON_HOURS,
) -> bool:
    """True when a non-TRAVEL active block overlaps [now, now + horizon]."""
    horizon = now + timedelta(hours=horizon_hours)
    for block in blocks or []:
        if block.get("flexibility") == _SKIPPED_FLEXIBILITY:
            continue
        if str(block.get("status") or "").upper() in _INACTIVE_STATUSES:
            continue
        try:
            start_dt = scheduler._parse_dt(str(block.get("start_time") or ""))
            end_dt = scheduler._parse_dt(str(block.get("end_time") or ""))
        except Exception:
            continue
        if end_dt >= now and start_dt <= horizon:
            return True
    return False
