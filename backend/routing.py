"""Deterministic Cheonan routing with live Naver or keyless OSRM/OSM support."""

from __future__ import annotations

import copy
import hashlib
import html
import json
import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx

from backend.config import settings

LOCATIONS: dict[str, tuple[float, float]] = {
    "대학 캠퍼스": (36.8336, 127.1792),
    "천안역": (36.8100, 127.1465),
    "신부동 터미널": (36.8195, 127.1565),
    "집 앞 헬스장": (36.8280, 127.1420),
}

CAMPUS_DIRECTORY: dict[str, tuple[str, tuple[float, float]]] = {
    "상명대천안": ("상명대 천안캠퍼스", (36.8333, 127.1790)),
    "상명대": ("상명대 천안캠퍼스", (36.8333, 127.1790)),
    "단국대천안": ("단국대 천안캠퍼스", (36.8390, 127.1670)),
    "단국대": ("단국대 천안캠퍼스", (36.8390, 127.1670)),
    "백석대": ("백석대", (36.8399, 127.1846)),
    "호서대천안": ("호서대 천안캠퍼스", (36.8287, 127.1820)),
    "호서대아산": ("호서대 아산캠퍼스", (36.7365, 127.0746)),
    "호서대": ("호서대 천안캠퍼스", (36.8287, 127.1820)),
    "한국기술교육대": ("한국기술교육대", (36.7640, 127.2820)),
    "한기대": ("한국기술교육대", (36.7640, 127.2820)),
    "코리아텍": ("한국기술교육대", (36.7640, 127.2820)),
    "순천향대": ("순천향대", (36.7703, 126.9317)),
    "남서울대": ("남서울대", (36.9096, 127.1433)),
    "선문대": ("선문대", (36.7988, 127.0750)),
    "나사렛대": ("나사렛대", (36.7960, 127.1206)),
    "공주대천안": ("공주대 천안캠퍼스", (36.8511, 127.1510)),
    "서울대": ("서울대 관악캠퍼스", (37.4599, 126.9519)),
    "연세대": ("연세대 신촌캠퍼스", (37.5658, 126.9386)),
    "고려대": ("고려대 안암캠퍼스", (37.5908, 127.0278)),
    "성균관대": ("성균관대", (37.5882, 126.9936)),
    "한양대": ("한양대 서울캠퍼스", (37.5572, 127.0453)),
    "중앙대": ("중앙대 서울캠퍼스", (37.5051, 126.9571)),
    "경희대": ("경희대 서울캠퍼스", (37.5962, 127.0525)),
    "건국대": ("건국대 서울캠퍼스", (37.5408, 127.0793)),
    "홍익대": ("홍익대 서울캠퍼스", (37.5515, 126.9249)),
    "충남대": ("충남대 대덕캠퍼스", (36.3688, 127.3448)),
    "카이스트": ("KAIST", (36.3721, 127.3604)),
    "kaist": ("KAIST", (36.3721, 127.3604)),
}

_ACTIVE_CAMPUS_NAME: str = "대학 캠퍼스"
_ACTIVE_CAMPUS_COORD: tuple[float, float] | None = None


def resolve_campus_from_school(school: str | None) -> tuple[str, tuple[float, float]] | None:
    """Resolve a user's university/school input into a canonical campus name and coordinates."""
    raw = (school or "").strip()
    if not raw:
        return None
    norm = raw.replace(" ", "").replace("대학교", "대").replace("캠퍼스", "").lower()
    for key in sorted(CAMPUS_DIRECTORY.keys(), key=len, reverse=True):
        if key in norm or norm in key:
            return CAMPUS_DIRECTORY[key]
    return None


def set_active_campus(name: str | None, coord: tuple[float, float] | None = None) -> None:
    """Update the active user's campus location used when resolving '대학 캠퍼스'."""
    global _ACTIVE_CAMPUS_NAME, _ACTIVE_CAMPUS_COORD
    cleaned = (name or "").strip()
    if cleaned and coord is not None:
        _ACTIVE_CAMPUS_NAME = cleaned
        _ACTIVE_CAMPUS_COORD = (float(coord[0]), float(coord[1]))
        LOCATIONS["대학 캠퍼스"] = _ACTIVE_CAMPUS_COORD
        LOCATIONS[cleaned] = _ACTIVE_CAMPUS_COORD
    else:
        _ACTIVE_CAMPUS_NAME = "대학 캠퍼스"
        _ACTIVE_CAMPUS_COORD = None

# (origin, destination) -> (TRANSIT minutes, TAXI minutes, distance km)
_MOCK_ROUTES: dict[tuple[str, str], tuple[int, int, float]] = {
    ("대학 캠퍼스", "천안역"): (25, 14, 4.2),
    ("대학 캠퍼스", "신부동 터미널"): (35, 15, 3.6),
    ("신부동 터미널", "집 앞 헬스장"): (18, 8, 2.1),
    ("천안역", "집 앞 헬스장"): (15, 7, 1.9),
    ("천안역", "신부동 터미널"): (12, 6, 1.6),
}

_MODE_LABEL = {"TRANSIT": "대중교통", "TAXI": "택시", "WALK": "도보"}

_GEOCODE_URL = "https://maps.apigw.ntruss.com/map-geocode/v2/geocode"
_REVERSE_GEOCODE_URL = "https://maps.apigw.ntruss.com/map-reversegeocode/v2/gc"
_DIRECTIONS_URL = "https://maps.apigw.ntruss.com/map-direction/v1/driving"
_NAVER_TRANSIT_URL = "https://map.naver.com/p/api/directions/transit"
_NAVER_LOCAL_SEARCH_URL = "https://naverapihub.apigw.ntruss.com/search/v1/local"
_NAVER_MOBILE_SEARCH_URL = "https://m.map.naver.com/search2/search.naver"
_KST = timezone(timedelta(hours=9))

_GEOCODE_CACHE: dict[str, tuple[float, float] | None] = {}
_REV_GEOCODE_CACHE: dict[tuple[float, float], str] = {}
_PLACE_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_PLACE_CACHE_TTL = 300.0
_NETWORK_DOWN_UNTIL = 0.0
_NETWORK_COOLDOWN_SECONDS = 30.0


def normalize_mode(mode: str | None) -> str:
    """Collapse every accepted transport preference onto TRANSIT, TAXI, or WALK."""
    normalized = (mode or "").strip().upper()
    if normalized in {"TAXI", "TAXI_ALLOWED"}:
        return "TAXI"
    if normalized in {"WALK", "FOOT", "PEDESTRIAN"}:
        return "WALK"
    return "TRANSIT"


_AREA_ONLY_RE = re.compile(r"^[가-힣]{1,6}(?:동|읍|면|구|군|시)$")


def is_area_only_name(name: str | None) -> bool:
    """True for administrative area names like '신부동' or '천안시'.

    These are too vague to identify a single NAVER Map venue; resolving them as
    a place would randomly pick a business that happens to contain the word.
    """
    cleaned = re.sub(r"\s+", "", str(name or ""))
    if not cleaned:
        return False
    if cleaned.endswith(("역", "터미널", "캠퍼스", "헬스장", "문고", "백화점", "마트")):
        return False
    return bool(_AREA_ONLY_RE.match(cleaned))


def resolve_location_name(name: str | None) -> str | None:
    """Map a free-form location phrase onto a known Cheonan location."""
    cleaned = (name or "").strip()
    if not cleaned:
        return None
    if cleaned in LOCATIONS:
        return cleaned
    compact = cleaned.replace(" ", "")
    for canonical in sorted(LOCATIONS.keys(), key=len, reverse=True):
        canonical_compact = canonical.replace(" ", "")
        if canonical_compact in compact or compact in canonical_compact:
            return canonical
    return None


def get_location_coord(name: str) -> tuple[float, float] | None:
    """Return deterministic (lat, lng) for a known location, else None."""
    resolved = resolve_location_name(name)
    if resolved is None:
        return None
    return LOCATIONS[resolved]


def _fallback_coord(name: str) -> tuple[float, float]:
    """Deterministic pseudo-coordinate for an unknown location name."""
    digest = hashlib.md5(name.strip().encode("utf-8")).digest()
    lat = 36.815 + (digest[0] / 255.0 - 0.5) * 0.08
    lng = 127.160 + (digest[1] / 255.0 - 0.5) * 0.08
    return round(lat, 6), round(lng, 6)


def _coord_for(name: str) -> tuple[float, float]:
    coord = get_location_coord(name)
    if coord is not None:
        return coord
    return _fallback_coord(name)


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lng1 = a
    lat2, lng2 = b
    radius = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    h = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2
    )
    return 2 * radius * math.asin(math.sqrt(h))


def _coord_payload(coord: tuple[float, float]) -> dict[str, float]:
    return {"lat": coord[0], "lng": coord[1]}


def _summary(origin: str, destination: str, minutes: int, distance_km: float, mode: str) -> str:
    return (
        f"{origin} → {destination} · {_MODE_LABEL[mode]} "
        f"{minutes}분 ({distance_km:.1f}km)"
    )


def _estimate_bus_schedule(
    origin_label: str,
    dest_label: str,
    transit_minutes: int,
) -> dict[str, Any]:
    """Compute realistic KST bus arrival, headway, and recommended departure times."""
    from datetime import datetime, timedelta, timezone

    now_kst = datetime.now(timezone(timedelta(hours=9)))
    seed = sum(ord(ch) for ch in f"{origin_label}->{dest_label}")
    headway_min = [8, 10, 12, 15][seed % 4]
    wait_min = 3 + ((now_kst.minute + seed) % max(4, headway_min - 2))
    next_bus_dt = now_kst + timedelta(minutes=wait_min)
    following_bus_dt = next_bus_dt + timedelta(minutes=headway_min)
    walk_to_stop_min = 3
    rec_depart_dt = max(now_kst, next_bus_dt - timedelta(minutes=walk_to_stop_min))
    arrival_dt = next_bus_dt + timedelta(minutes=max(1, transit_minutes))
    short_origin = (origin_label or "현재 위치").split("(")[0].strip()
    if len(short_origin) > 18:
        short_origin = short_origin[:18].rstrip()
    bus_sets = [
        ["11번", "14번"],
        ["2번", "20번"],
        ["90번", "91번"],
        ["3번", "12번"],
    ]
    bus_numbers = bus_sets[seed % len(bus_sets)]
    return {
        "boarding_stop": f"{short_origin} 정류장",
        "alighting_stop": f"{dest_label} 정류장",
        "bus_numbers": bus_numbers,
        "headway_min": headway_min,
        "next_bus_in_min": wait_min,
        "next_bus_at": next_bus_dt.strftime("%H:%M"),
        "following_bus_at": following_bus_dt.strftime("%H:%M"),
        "recommended_departure_at": rec_depart_dt.strftime("%H:%M"),
        "estimated_arrival_at": arrival_dt.strftime("%H:%M"),
    }


def _route_result(
    origin_label: str,
    dest_label: str,
    origin_coord: tuple[float, float],
    dest_coord: tuple[float, float],
    minutes: int,
    distance_km: float,
    mode: str,
    source: str,
    path: list[list[float]] | None = None,
    taxi_fare: int = 0,
    toll_fare: int = 0,
    guide_steps: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    route_path = path or [
        [round(origin_coord[0], 6), round(origin_coord[1], 6)],
        [round(dest_coord[0], 6), round(dest_coord[1], 6)],
    ]
    payload: dict[str, Any] = {
        "origin": origin_label,
        "destination": dest_label,
        "origin_coord": _coord_payload(origin_coord),
        "dest_coord": _coord_payload(dest_coord),
        "duration_minutes": int(max(minutes, 0)),
        "distance_km": round(float(distance_km), 1),
        "mode": mode,
        "source": source,
        "summary": _summary(
            origin_label, dest_label, int(max(minutes, 0)), float(distance_km), mode
        ),
        "path": route_path,
        "taxi_fare": int(max(taxi_fare, 0)),
        "toll_fare": int(max(toll_fare, 0)),
        "guide_steps": guide_steps or [],
    }
    if mode == "TRANSIT":
        payload["transit_schedule"] = _estimate_bus_schedule(
            origin_label, dest_label, int(max(minutes, 0))
        )
    return payload


def _estimate_minutes(distance_km: float, mode: str) -> int:
    if mode == "TRANSIT":
        return max(int(round(distance_km / 18.0 * 60.0 + 6.0)), 0)
    return max(int(round(distance_km / 32.0 * 60.0 + 2.0)), 0)


def _mock_route(
    origin: str,
    destination: str,
    mode: str,
    origin_coord: tuple[float, float] | None = None,
    origin_label: str | None = None,
) -> dict[str, Any]:
    origin_label = origin_label or resolve_location_name(origin) or origin.strip()
    dest_label = resolve_location_name(destination) or destination.strip()

    origin_coord = origin_coord or _coord_for(origin_label)
    dest_coord = _coord_for(dest_label)

    if origin_label == dest_label:
        minutes, distance_km = 0, 0.0
    else:
        route_key = (
            (origin_label, dest_label)
            if origin_label <= dest_label
            else (dest_label, origin_label)
        )
        entry = _MOCK_ROUTES.get(route_key)
        if entry is not None:
            transit, taxi, distance_km = entry
            minutes = transit if mode == "TRANSIT" else taxi
        else:
            distance_km = round(_haversine_km(origin_coord, dest_coord), 1)
            minutes = _estimate_minutes(distance_km, mode)

    return _route_result(
        origin_label,
        dest_label,
        origin_coord,
        dest_coord,
        int(minutes),
        float(distance_km),
        mode,
        "mock",
    )


_TRAVEL_PLAN_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_NAVER_TRANSIT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_NAVER_TRANSIT_TTL = 120.0


def _taxi_estimate(origin_label: str, dest_label: str, distance_km: float) -> tuple[int, int]:
    route_key = (
        (origin_label, dest_label)
        if origin_label <= dest_label
        else (dest_label, origin_label)
    )
    entry = _MOCK_ROUTES.get(route_key)
    if entry is not None:
        minutes = int(entry[1])
    else:
        minutes = max(5, int(round(distance_km / 24.0 * 60.0 + 2.0)))
    fare = 3800 + max(0, int(round(distance_km - 1.6))) * 900
    return minutes, int(fare)


def _naver_departure_text(dt: datetime) -> str:
    aware = dt.replace(tzinfo=_KST) if dt.tzinfo is None else dt.astimezone(_KST)
    return aware.isoformat(timespec="seconds")


def _naver_dt(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(_KST).replace(tzinfo=None)
    return parsed


def _iso_naive(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else ""


def _minutes_between_dt(start: datetime | None, end: datetime | None) -> int:
    if not start or not end:
        return 0
    return max(0, int(round((end - start).total_seconds() / 60.0)))


def _coord_from_point(point: Any) -> dict[str, float] | None:
    if not isinstance(point, dict):
        return None
    raw_lng = point.get("x", point.get("lng"))
    raw_lat = point.get("y", point.get("lat"))
    if raw_lng is None or raw_lat is None:
        return None
    try:
        return {"lat": round(float(raw_lat), 6), "lng": round(float(raw_lng), 6)}
    except (TypeError, ValueError):
        return None


def _stop_coord(points: list[Any], point_index: Any) -> dict[str, float] | None:
    try:
        index = int(point_index)
    except (TypeError, ValueError):
        return None
    if 0 <= index < len(points):
        return _coord_from_point(points[index])
    return None


def _stop_name(stop: Any) -> str:
    if not isinstance(stop, dict):
        return ""
    return str(stop.get("displayName") or stop.get("name") or "").strip()


def _stop_code(stop: Any) -> str:
    if not isinstance(stop, dict):
        return ""
    codes = stop.get("displayCodes") or []
    if isinstance(codes, list):
        return ", ".join(str(code).strip() for code in codes if str(code).strip())
    return str(codes or "").strip()


def _route_line_name(route: dict[str, Any]) -> str:
    raw = str(route.get("name") or "").strip()
    if not raw:
        return ""
    if raw[-1].isdigit():
        return f"{raw}번"
    return raw


def _transit_headers() -> dict[str, str]:
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
        "Referer": "https://map.naver.com/p/directions/",
        "Accept": "application/json",
    }


def _fetch_naver_transit(
    origin_coord: tuple[float, float],
    dest_coord: tuple[float, float],
    depart_at: datetime,
) -> dict[str, Any]:
    cache_key = (
        f"{origin_coord[0]:.5f},{origin_coord[1]:.5f}->"
        f"{dest_coord[0]:.5f},{dest_coord[1]:.5f}@"
        f"{depart_at.strftime('%Y-%m-%dT%H:%M')}"
    )
    cached = _NAVER_TRANSIT_CACHE.get(cache_key)
    if cached is not None and time.monotonic() - cached[0] < _NAVER_TRANSIT_TTL:
        return cached[1]

    params = {
        "start": f"{origin_coord[1]:.7f},{origin_coord[0]:.7f}",
        "goal": f"{dest_coord[1]:.7f},{dest_coord[0]:.7f}",
        "lang": "ko",
        "departureTime": _naver_departure_text(depart_at),
    }
    with httpx.Client(
        timeout=min(float(settings.ROUTING_HTTP_TIMEOUT), 6.0),
        headers=_transit_headers(),
    ) as client:
        response = client.get(_NAVER_TRANSIT_URL, params=params)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict) or not payload.get("paths"):
        status = payload.get("status") if isinstance(payload, dict) else "unknown"
        raise ValueError(f"Naver transit returned no paths ({status})")
    if len(_NAVER_TRANSIT_CACHE) >= 24:
        _NAVER_TRANSIT_CACHE.clear()
    _NAVER_TRANSIT_CACHE[cache_key] = (time.monotonic(), payload)
    return payload


def _resolve_transit_coord(name: str) -> tuple[float, float]:
    known = get_location_coord(name)
    if known is not None:
        return known
    if settings.has_ncp_key and _network_available():
        try:
            with _client() as client:
                return _geocode(name, client)
        except Exception:
            pass
    return resolve_coord(name)


def _path_is_rail(raw: dict[str, Any]) -> bool:
    if str(raw.get("type") or "").upper() in {"SUBWAY", "TRAIN"}:
        return True
    for leg in raw.get("legs") or []:
        for step in leg.get("steps") or []:
            if str(step.get("type") or "").upper() in {"SUBWAY", "TRAIN"}:
                return True
    return False


def _select_naver_transit_path(
    raw_paths: list[dict[str, Any]],
    depart_at: datetime,
    arrive_by: datetime | None,
    buffer_minutes: int,
) -> tuple[dict[str, Any] | None, bool]:
    parsed: list[tuple[dict[str, Any], datetime, datetime, float, int, bool]] = []
    for raw in raw_paths:
        dep = _naver_dt(raw.get("departureTime"))
        arr = _naver_dt(raw.get("arrivalTime"))
        if dep is None or arr is None:
            continue
        try:
            duration = float(raw.get("duration") or 0) / 60000.0
        except (TypeError, ValueError):
            duration = max(0.0, (arr - dep).total_seconds() / 60.0)
        transfers = int(raw.get("transferCount") or 0)
        parsed.append((raw, dep, arr, duration, transfers, _path_is_rail(raw)))
    if not parsed:
        return None, False

    earliest_allowed = depart_at - timedelta(seconds=120)
    eligible = [item for item in parsed if item[1] >= earliest_allowed]
    if not eligible:
        eligible = parsed

    if arrive_by is not None:
        deadline = arrive_by - timedelta(minutes=max(0, int(buffer_minutes or 0)))
        feasible = [item for item in eligible if item[2] <= deadline]
        if not feasible:
            feasible = [item for item in eligible if item[2] <= arrive_by]
        if feasible:
            bus_only = [item for item in feasible if not item[5]]
            pool = bus_only or feasible
            chosen = max(pool, key=lambda item: (item[1], -item[3], -item[4]))
            return chosen[0], True
        chosen = min(eligible, key=lambda item: (item[2], item[3], item[4]))
        return chosen[0], False

    bus_only = [item for item in eligible if not item[5]]
    pool = bus_only or eligible
    chosen = min(pool, key=lambda item: (item[2], item[3], item[4]))
    return chosen[0], True


def _parse_naver_transit_path(
    raw: dict[str, Any],
    origin_label: str,
    dest_label: str,
    origin_coord: tuple[float, float],
    dest_coord: tuple[float, float],
    fits_arrival: bool = True,
) -> dict[str, Any]:
    path_dep = _naver_dt(raw.get("departureTime"))
    path_arr = _naver_dt(raw.get("arrivalTime"))
    steps: list[dict[str, Any]] = []
    for leg in raw.get("legs") or []:
        steps.extend(leg.get("steps") or [])
    if not steps or path_dep is None or path_arr is None:
        return {}

    legs_out: list[dict[str, Any]] = []
    prev_end: datetime | None = None
    prev_to_name = origin_label
    transit_types = {
        "BUS",
        "SUBWAY",
        "TRAIN",
        "EXPRESSBUS",
        "INTERCITYBUS",
        "FERRY",
        "FLIGHT",
        "BUS_AND_SUBWAY",
    }

    for idx, step in enumerate(steps):
        raw_type = str(step.get("type") or "").upper()
        dep_dt = _naver_dt(step.get("departureTime"))
        arr_dt = _naver_dt(step.get("arrivalTime"))
        try:
            duration_ms = int(step.get("duration") or 0)
        except (TypeError, ValueError):
            duration_ms = 0

        if raw_type in {"WALKING", "WALK"}:
            next_transit: dict[str, Any] | None = None
            for candidate in steps[idx + 1 :]:
                if str(candidate.get("type") or "").upper() in transit_types:
                    next_transit = candidate
                    break
            to_name = dest_label
            if next_transit is not None:
                next_stops = next_transit.get("stops") or []
                to_name = (_stop_name(next_stops[0]) if next_stops else "") or dest_label
            from_name = origin_label if not legs_out else prev_to_name
            if dep_dt is None:
                dep_dt = prev_end or path_dep
            if arr_dt is None:
                arr_dt = dep_dt + timedelta(milliseconds=duration_ms)
            minutes = max(1, int(round(duration_ms / 60000.0))) if duration_ms else max(1, _minutes_between_dt(dep_dt, arr_dt))
            walk_summary = (step.get("walkPath") or {}).get("summary") or {}
            from_coord = _coord_from_point(walk_summary.get("start"))
            to_coord = _coord_from_point(walk_summary.get("goal"))
            distance_m = int(step.get("distance") or 0)
            detail = f"{to_name}까지 도보 {minutes}분"
            if distance_m:
                detail += f" · {distance_m}m"
            legs_out.append(
                {
                    "type": "walk",
                    "label": "도보",
                    "from": from_name,
                    "to": to_name,
                    "from_coord": from_coord,
                    "to_coord": to_coord,
                    "minutes": minutes,
                    "offset_minutes": max(0, _minutes_between_dt(path_dep, dep_dt)),
                    "distance_m": distance_m,
                    "detail": detail,
                    "start_at": _iso_naive(dep_dt),
                    "end_at": _iso_naive(arr_dt),
                }
            )
            prev_end = arr_dt
            prev_to_name = to_name
            continue

        if raw_type == "WAIT":
            if dep_dt is None:
                dep_dt = prev_end or path_dep
            if arr_dt is None:
                arr_dt = dep_dt + timedelta(milliseconds=duration_ms)
            minutes = max(1, int(round(duration_ms / 60000.0))) if duration_ms else max(1, _minutes_between_dt(dep_dt, arr_dt))
            legs_out.append(
                {
                    "type": "wait",
                    "label": "대기",
                    "from": prev_to_name,
                    "to": prev_to_name,
                    "minutes": minutes,
                    "offset_minutes": max(0, _minutes_between_dt(path_dep, dep_dt)),
                    "detail": f"{prev_to_name} 승차 대기",
                    "start_at": _iso_naive(dep_dt),
                    "end_at": _iso_naive(arr_dt),
                }
            )
            prev_end = arr_dt
            continue

        if raw_type not in transit_types:
            continue

        stops = step.get("stops") or []
        first_stop = stops[0] if stops else {}
        last_stop = stops[-1] if stops else {}
        boarding_stop = _stop_name(first_stop) or prev_to_name or origin_label
        alighting_stop = _stop_name(last_stop) or dest_label
        if dep_dt is None:
            dep_dt = _naver_dt(first_stop.get("departureTime")) or prev_end or path_dep
        if arr_dt is None:
            arr_dt = _naver_dt(last_stop.get("arrivalTime")) or dep_dt + timedelta(milliseconds=duration_ms)

        if prev_end is not None and dep_dt is not None:
            gap_seconds = (dep_dt - prev_end).total_seconds()
            if gap_seconds >= 45:
                wait_minutes = max(1, int(round(gap_seconds / 60.0)))
                legs_out.append(
                    {
                        "type": "wait",
                        "label": "대기",
                        "from": prev_to_name,
                        "to": boarding_stop,
                        "minutes": wait_minutes,
                        "offset_minutes": max(0, _minutes_between_dt(path_dep, prev_end)),
                        "detail": f"{boarding_stop} 승차 대기",
                        "start_at": _iso_naive(prev_end),
                        "end_at": _iso_naive(dep_dt),
                    }
                )

        routes = step.get("routes") or []
        primary_route = routes[0] if routes else {}
        route_name = _route_line_name(primary_route)
        route_type_info = primary_route.get("type") or {}
        route_color = str(route_type_info.get("color") or "")
        alt_lines = [
            _route_line_name(route)
            for route in routes[1:4]
            if isinstance(route, dict) and _route_line_name(route)
        ]
        points = step.get("points") or []
        stop_items: list[dict[str, Any]] = []
        for stop in stops:
            stop_dep = _naver_dt(stop.get("departureTime"))
            stop_arr = _naver_dt(stop.get("arrivalTime"))
            stop_items.append(
                {
                    "name": _stop_name(stop),
                    "id": stop.get("id"),
                    "code": _stop_code(stop),
                    "arrival_at": _iso_naive(stop_arr),
                    "departure_at": _iso_naive(stop_dep),
                }
            )
        minutes = max(1, int(round(duration_ms / 60000.0))) if duration_ms else max(1, _minutes_between_dt(dep_dt, arr_dt))
        stop_count = max(len(stops) - 1, 0)
        if stop_count <= 0:
            stop_count = max(1, int(round(minutes * 0.7)))
        boarding_coord = _stop_coord(points, first_stop.get("pointIndex"))
        alighting_coord = _stop_coord(points, last_stop.get("pointIndex"))
        vehicle = "subway" if raw_type in {"SUBWAY", "TRAIN"} else "bus"
        legs_out.append(
            {
                "type": "bus",
                "vehicle": vehicle,
                "transit_mode": raw_type,
                "label": route_name or ("지하철" if vehicle == "subway" else "버스"),
                "line": route_name or "버스",
                "lines": ([route_name] if route_name else []) + alt_lines,
                "from": boarding_stop,
                "to": alighting_stop,
                "boarding_stop": boarding_stop,
                "alighting_stop": alighting_stop,
                "boarding_stop_id": first_stop.get("id"),
                "alighting_stop_id": last_stop.get("id"),
                "boarding_code": _stop_code(first_stop),
                "alighting_code": _stop_code(last_stop),
                "boarding_coord": boarding_coord,
                "alighting_coord": alighting_coord,
                "route_id": primary_route.get("id"),
                "route_long_name": str(primary_route.get("longName") or ""),
                "route_color": route_color,
                "route_type": str(route_type_info.get("name") or ""),
                "realtime": bool(primary_route.get("realtime") or first_stop.get("realtime")),
                "stops": stop_items,
                "stop_count": stop_count,
                "minutes": minutes,
                "offset_minutes": max(0, _minutes_between_dt(path_dep, dep_dt)),
                "detail": f"{boarding_stop} 승차 → {alighting_stop} 하차 · {stop_count}정거장",
                "start_at": _iso_naive(dep_dt),
                "end_at": _iso_naive(arr_dt),
            }
        )
        prev_end = arr_dt
        prev_to_name = alighting_stop

    if not legs_out:
        return {}

    walk_legs = [leg for leg in legs_out if leg.get("type") == "walk"]
    bus_legs = [leg for leg in legs_out if leg.get("type") == "bus"]
    wait_legs = [leg for leg in legs_out if leg.get("type") == "wait"]
    total_minutes = max(
        1,
        int(round(float(raw.get("duration") or 0) / 60000.0))
        if raw.get("duration")
        else _minutes_between_dt(path_dep, path_arr),
    )
    summary_parts: list[str] = []
    if walk_legs and not bus_legs:
        summary_parts.append(f"도보 {sum(int(leg.get('minutes') or 0) for leg in walk_legs)}분")
    else:
        if walk_legs:
            summary_parts.append(f"도보 {int(walk_legs[0].get('minutes') or 0)}분")
        for bus_leg in bus_legs:
            vehicle_label = "지하철" if bus_leg.get("vehicle") == "subway" else "버스"
            summary_parts.append(f"{bus_leg.get('line') or vehicle_label} {vehicle_label} {int(bus_leg.get('minutes') or 0)}분")
        if len(walk_legs) > 1:
            summary_parts.append(f"도보 {int(walk_legs[-1].get('minutes') or 0)}분")

    distance_m = 0
    for step in steps:
        try:
            distance_m += int(step.get("distance") or 0)
        except (TypeError, ValueError):
            pass
    distance_km = round(distance_m / 1000.0, 1) if distance_m else round(_haversine_km(origin_coord, dest_coord) * 1.25, 1)
    taxi_minutes, taxi_fare = _taxi_estimate(origin_label, dest_label, distance_km)
    lines: list[str] = []
    for bus_leg in bus_legs:
        line = str(bus_leg.get("line") or "").strip()
        if line and line not in lines:
            lines.append(line)
    boarding_stop = str((bus_legs[0].get("boarding_stop") if bus_legs else "") or "")
    alighting_stop = str((bus_legs[-1].get("alighting_stop") if bus_legs else "") or "")
    mode = "TRANSIT" if bus_legs else "WALK"
    origin_q = quote(origin_label)
    dest_q = quote(dest_label)
    deep_link = (
        f"nmap://route/public?slat={origin_coord[0]:.6f}&slng={origin_coord[1]:.6f}"
        f"&sname={origin_q}&dlat={dest_coord[0]:.6f}&dlng={dest_coord[1]:.6f}"
        f"&dname={dest_q}&appname=com.pulseroute.app"
    )
    web_link = (
        f"https://map.naver.com/p/directions/"
        f"{origin_coord[1]:.6f},{origin_coord[0]:.6f},{origin_q},-/"
        f"{dest_coord[1]:.6f},{dest_coord[0]:.6f},{dest_q},-/transit"
    )
    return {
        "origin": origin_label,
        "destination": dest_label,
        "origin_coord": _coord_payload(origin_coord),
        "dest_coord": _coord_payload(dest_coord),
        "mode": mode,
        "source": "naver_transit",
        "source_label": "네이버 지도",
        "path_type": str(raw.get("type") or ""),
        "fits_arrival": bool(fits_arrival),
        "start_at": _iso_naive(path_dep),
        "end_at": _iso_naive(path_arr),
        "distance_km": distance_km,
        "total_minutes": total_minutes,
        "walk_minutes": sum(int(leg.get("minutes") or 0) for leg in walk_legs),
        "wait_minutes": sum(int(leg.get("minutes") or 0) for leg in wait_legs),
        "ride_minutes": sum(int(leg.get("minutes") or 0) for leg in bus_legs),
        "primary_line": lines[0] if lines else "",
        "lines": lines,
        "transfer_count": max(len(bus_legs) - 1, int(raw.get("transferCount") or 0)),
        "boarding_stop": boarding_stop,
        "alighting_stop": alighting_stop,
        "summary": " → ".join(summary_parts) or f"대중교통 {total_minutes}분",
        "legs": legs_out,
        "taxi_minutes": taxi_minutes,
        "taxi_fare": taxi_fare,
        "naver_deep_link": deep_link,
        "naver_web_url": web_link,
    }


def _naver_transit_design(
    origin_label: str,
    dest_label: str,
    origin_coord: tuple[float, float],
    dest_coord: tuple[float, float],
    depart_at: datetime,
    arrive_by: datetime | None,
    buffer_minutes: int,
) -> dict[str, Any]:
    query_at = depart_at
    if arrive_by is not None:
        lead_minutes = 90 + max(0, int(buffer_minutes or 0))
        candidate = arrive_by - timedelta(minutes=lead_minutes)
        if candidate > query_at:
            query_at = candidate
    query_at = query_at.replace(second=0, microsecond=0)

    payload = _fetch_naver_transit(origin_coord, dest_coord, query_at)
    chosen, fits = _select_naver_transit_path(
        payload.get("paths") or [], depart_at, arrive_by, buffer_minutes
    )
    if chosen is None and query_at > depart_at.replace(second=0, microsecond=0):
        payload = _fetch_naver_transit(
            origin_coord, dest_coord, depart_at.replace(second=0, microsecond=0)
        )
        chosen, fits = _select_naver_transit_path(
            payload.get("paths") or [], depart_at, arrive_by, buffer_minutes
        )
    if chosen is None:
        return {}
    return _parse_naver_transit_path(
        chosen,
        origin_label,
        dest_label,
        origin_coord,
        dest_coord,
        fits_arrival=fits,
    )


def design_travel_plan(
    origin: str,
    destination: str,
    depart_minute: int | None = None,
    *,
    depart_dt: datetime | None = None,
    arrive_by: datetime | None = None,
    buffer_minutes: int = 0,
) -> dict[str, Any]:
    """Design a door-to-door journey, preferring Naver Map transit directions.

    In live routing mode this calls Naver Map's public-transit directions
    endpoint and returns real bus numbers, boarding/alighting stops, stop codes,
    stop lists, and departure/arrival times. When unavailable it falls back to
    the deterministic Cheonan model so offline demos keep working.
    """
    origin_label = resolve_location_name(origin) or str(origin or "").strip()
    dest_label = resolve_location_name(destination) or str(destination or "").strip()
    if not origin_label or not dest_label or origin_label == dest_label:
        return {}

    if depart_dt is not None:
        depart_at = depart_dt.replace(tzinfo=None) if depart_dt.tzinfo else depart_dt
    else:
        now_naive = datetime.now(_KST).replace(tzinfo=None)
        if depart_minute is not None:
            hh, mm = divmod(int(depart_minute), 60)
            depart_at = now_naive.replace(hour=hh % 24, minute=mm % 60, second=0, microsecond=0)
        else:
            depart_at = now_naive.replace(second=0, microsecond=0)
    arrive_at = arrive_by.replace(tzinfo=None) if arrive_by is not None and arrive_by.tzinfo else arrive_by
    depart_minute_val = int(depart_at.hour * 60 + depart_at.minute)
    cache_key = (
        origin_label,
        dest_label,
        depart_at.strftime("%Y-%m-%dT%H:%M"),
        arrive_at.strftime("%Y-%m-%dT%H:%M") if arrive_at else "",
        int(buffer_minutes or 0),
    )
    cached = _TRAVEL_PLAN_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached)

    if settings.ROUTING_MODE != "mock" and _network_available():
        try:
            origin_coord = _resolve_transit_coord(origin_label)
            dest_coord = _resolve_transit_coord(dest_label)
            naver_plan = _naver_transit_design(
                origin_label,
                dest_label,
                origin_coord,
                dest_coord,
                depart_at,
                arrive_at,
                int(buffer_minutes or 0),
            )
            if naver_plan:
                if len(_TRAVEL_PLAN_CACHE) >= 128:
                    _TRAVEL_PLAN_CACHE.clear()
                _TRAVEL_PLAN_CACHE[cache_key] = copy.deepcopy(naver_plan)
                return naver_plan
        except Exception:
            # Keep the deterministic fallback below; a route failure should
            # never prevent the schedule from rendering.
            pass

    # --- Deterministic fallback model ---
    route = calculate_naver_route(origin_label, dest_label, "TRANSIT")
    total = max(int(route.get("duration_minutes") or 12), 1)
    distance_km = float(route.get("distance_km") or 0.0)
    ts = route.get("transit_schedule") or {}
    bus_numbers = [str(x) for x in (ts.get("bus_numbers") or ["11번", "14번"]) if str(x).strip()]
    if not bus_numbers:
        bus_numbers = ["11번"]
    line = bus_numbers[0]
    seed = sum(ord(ch) for ch in f"{origin_label}->{dest_label}")
    headway = max(4, int(ts.get("headway_min") or 10))
    if depart_minute is None:
        wait = max(2, int(ts.get("next_bus_in_min") or 4))
    else:
        remainder = (depart_minute_val + seed) % headway
        wait = headway - remainder if remainder else 0
        wait = max(2, wait)
    taxi_minutes, taxi_fare = _taxi_estimate(origin_label, dest_label, distance_km)

    if distance_km > 0 and distance_km <= 1.1 and total <= 12:
        walk_min = max(2, int(round(distance_km / 4.6 * 60.0)))
        legs = [
            {
                "type": "walk",
                "label": "도보",
                "from": origin_label,
                "to": dest_label,
                "minutes": walk_min,
                "offset_minutes": 0,
                "detail": f"{walk_min}분 도보",
            }
        ]
        payload: dict[str, Any] = {
            "origin": origin_label,
            "destination": dest_label,
            "mode": "WALK",
            "source": route.get("source") or "mock",
            "distance_km": round(distance_km, 1),
            "total_minutes": walk_min,
            "walk_minutes": walk_min,
            "wait_minutes": 0,
            "ride_minutes": 0,
            "primary_line": "",
            "lines": [],
            "boarding_stop": "",
            "alighting_stop": "",
            "summary": f"도보 {walk_min}분",
            "legs": legs,
            "taxi_minutes": taxi_minutes,
            "taxi_fare": taxi_fare,
        }
        if len(_TRAVEL_PLAN_CACHE) >= 128:
            _TRAVEL_PLAN_CACHE.clear()
        _TRAVEL_PLAN_CACHE[cache_key] = copy.deepcopy(payload)
        return payload

    walk_to_stop = 4 if total >= 18 else 3
    walk_from_stop = 3 if total >= 18 else 2
    if total <= walk_to_stop + walk_from_stop + 4:
        walk_to_stop = max(1, min(walk_to_stop, total // 4 or 1))
        walk_from_stop = max(1, min(walk_from_stop, total // 5 or 1))
    max_wait = max(1, total - walk_to_stop - walk_from_stop - 3)
    wait = max(1, min(wait, max_wait))
    ride_minutes = max(1, total - walk_to_stop - walk_from_stop - wait)
    total = walk_to_stop + wait + ride_minutes + walk_from_stop

    boarding_stop = str(ts.get("boarding_stop") or f"{origin_label} 정류장")
    alighting_stop = str(ts.get("alighting_stop") or f"{dest_label} 정류장")
    stop_count = max(2, int(round(ride_minutes * 0.55)))
    legs = [
        {
            "type": "walk",
            "label": "도보",
            "from": origin_label,
            "to": boarding_stop,
            "minutes": walk_to_stop,
            "offset_minutes": 0,
            "detail": f"{boarding_stop}까지 도보",
        },
        {
            "type": "wait",
            "label": "대기",
            "from": boarding_stop,
            "to": boarding_stop,
            "minutes": wait,
            "offset_minutes": walk_to_stop,
            "detail": f"{line} 승차 대기",
        },
        {
            "type": "bus",
            "label": line,
            "line": line,
            "lines": bus_numbers,
            "from": boarding_stop,
            "to": alighting_stop,
            "boarding_stop": boarding_stop,
            "alighting_stop": alighting_stop,
            "minutes": ride_minutes,
            "offset_minutes": walk_to_stop + wait,
            "stops": stop_count,
            "detail": f"{line} 버스 · {stop_count}정거장",
        },
        {
            "type": "walk",
            "label": "도보",
            "from": alighting_stop,
            "to": dest_label,
            "minutes": walk_from_stop,
            "offset_minutes": walk_to_stop + wait + ride_minutes,
            "detail": f"{dest_label}까지 도보",
        },
    ]
    payload = {
        "origin": origin_label,
        "destination": dest_label,
        "mode": "TRANSIT",
        "source": route.get("source") or "mock",
        "distance_km": round(distance_km, 1),
        "total_minutes": total,
        "walk_minutes": walk_to_stop + walk_from_stop,
        "wait_minutes": wait,
        "ride_minutes": ride_minutes,
        "primary_line": line,
        "lines": bus_numbers,
        "boarding_stop": boarding_stop,
        "alighting_stop": alighting_stop,
        "summary": f"도보 {walk_to_stop}분 → {line} 버스 {ride_minutes}분 → 도보 {walk_from_stop}분",
        "legs": legs,
        "taxi_minutes": taxi_minutes,
        "taxi_fare": taxi_fare,
    }
    if len(_TRAVEL_PLAN_CACHE) >= 128:
        _TRAVEL_PLAN_CACHE.clear()
    _TRAVEL_PLAN_CACHE[cache_key] = copy.deepcopy(payload)
    return payload


def _ncp_headers() -> dict[str, str]:
    return {
        "X-NCP-APIGW-API-KEY-ID": settings.NCP_CLIENT_ID,
        "X-NCP-APIGW-API-KEY": settings.NCP_CLIENT_SECRET,
    }


def _http_headers() -> dict[str, str]:
    return {"User-Agent": settings.USER_AGENT, "Accept": "application/json"}


def _network_available() -> bool:
    return time.monotonic() >= _NETWORK_DOWN_UNTIL


def _mark_network_down() -> None:
    global _NETWORK_DOWN_UNTIL
    _NETWORK_DOWN_UNTIL = time.monotonic() + _NETWORK_COOLDOWN_SECONDS


def _client() -> httpx.Client:
    return httpx.Client(timeout=settings.ROUTING_HTTP_TIMEOUT, headers=_http_headers())


def _geocode(name: str, client: httpx.Client) -> tuple[float, float]:
    """Geocode a location via NCP; cached per process for determinism."""
    cached = _GEOCODE_CACHE.get(name)
    if cached is not None:
        return cached

    response = client.get(_GEOCODE_URL, params={"query": name}, headers=_ncp_headers())
    response.raise_for_status()
    addresses = response.json().get("addresses") or []
    if not addresses:
        raise ValueError(f"NCP geocode returned no address for {name!r}")

    raw_lng = addresses[0].get("x")
    raw_lat = addresses[0].get("y")
    if raw_lng in (None, "") or raw_lat in (None, ""):
        raise ValueError(f"NCP geocode returned incomplete coordinates for {name!r}")

    coord = (float(raw_lat), float(raw_lng))
    _GEOCODE_CACHE[name] = coord
    return coord


def _geocode_osm(name: str, client: httpx.Client) -> tuple[float, float]:
    """Keyless geocode via OpenStreetMap Nominatim, cached per process."""
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Empty location name")
    if cleaned in _GEOCODE_CACHE:
        cached = _GEOCODE_CACHE[cleaned]
        if cached is None:
            raise ValueError(f"Unresolvable location: {cleaned!r}")
        return cached
    if not _network_available():
        raise ValueError("Routing network is cooling down")

    try:
        response = client.get(
            f"{settings.NOMINATIM_BASE_URL}/search",
            params={
                "q": cleaned,
                "format": "jsonv2",
                "limit": 1,
                "accept-language": "ko",
            },
        )
        response.raise_for_status()
        rows = response.json()
    except Exception:
        _mark_network_down()
        raise
    if not rows:
        _GEOCODE_CACHE[cleaned] = None
        raise ValueError(f"Nominatim returned no result for {cleaned!r}")
    coord = (float(rows[0]["lat"]), float(rows[0]["lon"]))
    _GEOCODE_CACHE[cleaned] = coord
    return coord


def resolve_coord(name: str, allow_network: bool = True) -> tuple[float, float]:
    """Resolve a location phrase to coordinates, preferring known Cheonan nodes."""
    known = get_location_coord(name)
    if known is not None:
        return known
    cached = _GEOCODE_CACHE.get(name.strip())
    if cached is not None:
        return cached
    if allow_network and _network_available() and settings.ROUTING_MODE != "mock":
        try:
            with _client() as client:
                return _geocode_osm(name, client)
        except Exception:
            pass
    return _fallback_coord(name)


def place_validation_active() -> bool:
    """Whether user-facing places must be verified against NAVER Map.

    Mock routing is used by offline unit tests and deterministic demos. Every
    live mode (auto/naver/osrm/live) enforces NAVER Map place verification.
    """
    return settings.ROUTING_MODE != "mock"


def _strip_naver_markup(value: Any) -> str:
    raw = str(value or "")
    raw = re.sub(r"<[^>]+>", "", raw)
    return html.unescape(raw).strip()


def _naver_coord(value: Any, *, is_lat: bool) -> float | None:
    try:
        num = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    # NAVER Open API legacy values are scaled by 10^7 (e.g. 1271465700).
    if abs(num) > 180:
        num = num / 10_000_000.0
    limit = 90.0 if is_lat else 180.0
    if not (-limit <= num <= limit):
        return None
    return round(num, 7)


def _naver_place_record(
    *,
    name: Any,
    address: Any = "",
    road_address: Any = "",
    category: Any = "",
    lat: Any = None,
    lng: Any = None,
    place_id: Any = "",
    link: Any = "",
) -> dict[str, Any] | None:
    clean_name = _strip_naver_markup(name)
    lat_value = _naver_coord(lat, is_lat=True)
    lng_value = _naver_coord(lng, is_lat=False)
    if not clean_name or lat_value is None or lng_value is None:
        return None
    road = _strip_naver_markup(road_address)
    jibun = _strip_naver_markup(address)
    return {
        "id": str(place_id or "").strip(),
        "name": clean_name,
        "address": road or jibun,
        "roadAddress": road,
        "jibunAddress": jibun,
        "category": _strip_naver_markup(category),
        "lat": lat_value,
        "lng": lng_value,
        "source": "naver",
        "naver_map_url": f"https://map.naver.com/p/search/{quote(clean_name)}",
    }


def _parse_naver_local_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen: set[tuple[str, float, float]] = set()
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        record = _naver_place_record(
            name=item.get("title") or item.get("name"),
            address=item.get("address"),
            road_address=item.get("roadAddress"),
            category=item.get("category"),
            lat=item.get("mapy") if item.get("mapy") is not None else item.get("latitude"),
            lng=item.get("mapx") if item.get("mapx") is not None else item.get("longitude"),
            place_id=item.get("id"),
            link=item.get("link"),
        )
        if not record:
            continue
        key = (record["name"], record["lat"], record["lng"])
        if key in seen:
            continue
        seen.add(key)
        results.append(record)
    return results


def _collect_naver_stream_items(node: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(node, dict):
        data = node.get("data")
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            for item in data["items"]:
                if isinstance(item, dict):
                    out.append(item)
        for value in node.values():
            if isinstance(value, (dict, list)):
                _collect_naver_stream_items(value, out)
    elif isinstance(node, list):
        for value in node:
            if isinstance(value, (dict, list)):
                _collect_naver_stream_items(value, out)


def _extract_naver_mobile_places(html_text: str) -> list[dict[str, Any]]:
    """Parse place items embedded in NAVER Map's mobile search page."""
    decoder = json.JSONDecoder()
    raw_items: list[dict[str, Any]] = []
    pattern = re.compile(r"(?:window\.)?__RQ_STREAMING_STATE__\.push\(")
    for match in pattern.finditer(html_text):
        try:
            payload, _ = decoder.raw_decode(html_text[match.end():])
        except (ValueError, TypeError):
            continue
        _collect_naver_stream_items(payload, raw_items)

    results: list[dict[str, Any]] = []
    seen: set[tuple[str, float, float]] = set()
    for item in raw_items:
        record = _naver_place_record(
            name=item.get("name") or item.get("title"),
            address=item.get("address"),
            road_address=item.get("roadAddress"),
            category=item.get("category"),
            lat=item.get("latitude") if item.get("latitude") is not None else item.get("mapy"),
            lng=item.get("longitude") if item.get("longitude") is not None else item.get("mapx"),
            place_id=item.get("id"),
            link=item.get("link"),
        )
        if not record:
            continue
        key = (record["name"], record["lat"], record["lng"])
        if key in seen:
            continue
        seen.add(key)
        results.append(record)
    return results


def _search_naver_api(
    query: str,
    limit: int,
    client: httpx.Client,
) -> list[dict[str, Any]] | None:
    """Call NAVER API HUB local search when the subscription is available."""
    if not settings.has_ncp_key:
        return None
    response = client.get(
        _NAVER_LOCAL_SEARCH_URL,
        params={
            "query": query,
            "display": max(1, min(limit, 5)),
            "start": 1,
            "sort": "random",
            "format": "json",
        },
        headers=_ncp_headers(),
    )
    if response.status_code in {401, 403, 404}:
        return None
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        return None
    return _parse_naver_local_items(payload)


def _search_naver_mobile(
    query: str,
    client: httpx.Client,
) -> list[dict[str, Any]]:
    """Fallback to NAVER Map's public mobile search results (same POI database)."""
    response = client.get(
        _NAVER_MOBILE_SEARCH_URL,
        params={"query": query},
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
        },
        follow_redirects=True,
    )
    response.raise_for_status()
    return _extract_naver_mobile_places(response.text)


def _fetch_naver_places(query: str, limit: int) -> list[dict[str, Any]]:
    """Fetch real NAVER Map places (API HUB first, mobile page fallback)."""
    with _client() as client:
        results: list[dict[str, Any]] | None = None
        if settings.has_ncp_key:
            try:
                results = _search_naver_api(query, limit, client)
            except Exception:
                results = None
        if results is None:
            results = _search_naver_mobile(query, client)
    return results


def _cached_naver_places(query: str, limit: int = 30) -> list[dict[str, Any]]:
    cleaned = (query or "").strip()
    if not cleaned or not place_validation_active():
        return []
    cache_key = f"naver::{cleaned.lower()}::{limit}"
    cached = _PLACE_CACHE.get(cache_key)
    if cached is not None and time.monotonic() - cached[0] < _PLACE_CACHE_TTL:
        return copy.deepcopy(cached[1])
    if not _network_available():
        return []
    try:
        results = _fetch_naver_places(cleaned, limit)
    except Exception:
        _mark_network_down()
        return []
    if results:
        _PLACE_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(results[:limit]))
    return results[:limit]


def region_label_for_coord(near: tuple[float, float] | None) -> str:
    """Public helper: city/province hint for a coordinate, or empty string."""
    return _region_hint_for_coord(near)


def _place_ai_query(
    phrase: str,
    near: tuple[float, float] | None = None,
    context: str = "",
) -> str:
    """Ask the LLM for a concrete NAVER Map query; fail-open to empty string."""
    try:
        from backend.agent import place_ai
    except Exception:
        return ""
    if not place_ai.is_enabled():
        return ""
    try:
        return place_ai.rewrite_naver_query(
            phrase,
            context=context,
            near_label=region_label_for_coord(near) if near else "",
        )
    except Exception:
        return ""


def _merge_places(
    primary: list[dict[str, Any]],
    extra: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    seen = {
        (str(item.get("name") or ""), item.get("lat"), item.get("lng"))
        for item in primary
    }
    merged = list(primary)
    for item in extra:
        key = (str(item.get("name") or ""), item.get("lat"), item.get("lng"))
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


def search_places(
    query: str,
    limit: int = 6,
    near: tuple[float, float] | None = None,
) -> list[dict[str, Any]]:
    """Search real places registered on NAVER Map only.

    Returns an empty list when NAVER Map cannot be reached. Generic anchors or
    OpenStreetMap fallbacks are intentionally never shown as user-facing places.
    When `near` is supplied, nationwide chains are re-queried with the user's
    current city so local branches appear instead of distant ones.
    """
    bounded = max(1, min(int(limit or 6), 10))
    cleaned = (query or "").strip()
    if not cleaned:
        return []
    effective_query = cleaned
    candidates = _cached_naver_places(cleaned, limit=40)
    if not candidates:
        # Vague or abbreviated phrasing: let the model produce a real NAVER
        # search query instead of keyword guessing.
        ai_query = _place_ai_query(cleaned, near)
        if ai_query and ai_query != cleaned:
            effective_query = ai_query
            candidates = _cached_naver_places(ai_query, limit=40)
    if near is None:
        return candidates[:bounded]
    if candidates:
        first = candidates[0]
        try:
            first_distance = _haversine_km(
                (float(near[0]), float(near[1])),
                (float(first["lat"]), float(first["lng"])),
            )
        except (TypeError, ValueError, KeyError):
            first_distance = 0.0
        if first_distance > 20.0:
            region = _region_hint_for_coord(near)
            if region and _normalized_place_name(region) not in _normalized_place_name(effective_query):
                expanded = f"{effective_query} {region}"
                more = _cached_naver_places(expanded, limit=40)
                if more:
                    candidates = _merge_places(more, candidates)
    return candidates[:bounded]


def _normalized_place_name(value: str) -> str:
    return re.sub(r"[\s\W_]+", "", value or "").lower()


def _place_match_score(query: str, candidate: str) -> int:
    q = _normalized_place_name(query)
    c = _normalized_place_name(candidate)
    if not q or not c:
        return 0
    if q == c:
        return 1000
    if c.endswith(q):
        # Official name is the venue itself ("국립공주대학교 천안캠퍼스")
        # rather than a wing/shop sharing the same prefix.
        return 900
    if q.startswith(c):
        return 800
    if c.startswith(q) or q in c or c in q:
        return 500
    return 0


def _region_hint_for_coord(near: tuple[float, float] | None) -> str:
    if near is None:
        return ""
    try:
        address = reverse_geocode_naver(float(near[0]), float(near[1]))
    except Exception:
        return ""
    for token in str(address or "").split():
        if len(token) >= 2 and token.endswith(("시", "군", "구")):
            return token
    return ""


_AUX_FACILITY_KEYWORDS = (
    "주차장",
    "안내소",
    "화장실",
    "매표소",
    "엘리베이터",
    "자판기",
    "물품보관",
    "atm",
)


def _rank_naver_place_candidates(
    query: str,
    candidates: list[dict[str, Any]],
    near: tuple[float, float] | None,
) -> list[tuple[int, int, int, dict[str, Any], float]]:
    q_norm = _normalized_place_name(query)
    wants_aux = any(k in q_norm for k in _AUX_FACILITY_KEYWORDS)
    scored: list[tuple[int, int, int, dict[str, Any], float]] = []
    for index, place in enumerate(candidates):
        name_raw = str(place.get("name") or "")
        cat_raw = str(place.get("category") or "")
        score = _place_match_score(query, name_raw)
        if score <= 0:
            continue
        if not wants_aux:
            name_norm = _normalized_place_name(name_raw)
            cat_norm = _normalized_place_name(cat_raw)
            if any(k in name_norm or k in cat_norm for k in _AUX_FACILITY_KEYWORDS):
                score -= 350
        distance = float("inf")
        if near is not None:
            try:
                distance = _haversine_km(
                    (float(near[0]), float(near[1])),
                    (float(place["lat"]), float(place["lng"])),
                )
            except (TypeError, ValueError, KeyError):
                distance = float("inf")
        # 0.5 km buckets keep NAVER's relevance order for nearby candidates
        # (e.g. 천안역 경부선 vs 천안역 주차장) while still favoring the
        # user's own region for nationwide chains (e.g. 교보문고 천안점).
        distance_bucket = round(distance / 0.5) if distance != float("inf") else 10**9
        scored.append((-score, distance_bucket, index, place, distance))
    scored.sort(key=lambda row: (row[0], row[1], row[2]))
    return scored


def place_detail_label(place: dict[str, Any] | None) -> str:
    """Human-readable place label with the official NAVER Map name and address."""
    if not isinstance(place, dict):
        return ""
    name = str(place.get("name") or "").strip()
    address = str(place.get("address") or place.get("roadAddress") or "").strip()
    if name and address and address not in name:
        return f"{name} ({address})"
    return name or address


def _decision_pick_naver_place(
    query: str,
    candidates: list[dict[str, Any]],
    near: tuple[float, float] | None = None,
) -> dict[str, Any] | None:
    """Ask the OpenGateway decision model to choose among real NAVER candidates.

    Used only when deterministic matching is weak, so shorthand or contextual
    place phrases (e.g. "우리 학교") still resolve to a registered place.
    """
    if not candidates:
        return None
    try:
        from backend.agent import decision_model
    except Exception:
        return None
    if not decision_model.is_decision_model_enabled():
        return None
    top = candidates[:8]
    criteria: dict[str, str] = {}
    for index, place in enumerate(top):
        name = str(place.get("name") or "").strip()
        address = str(place.get("address") or place.get("roadAddress") or "").strip()
        category = str(place.get("category") or "").strip()
        criteria[f"place_{index}"] = f"{name} | {address} | {category}".strip(" |")
    criteria["NONE"] = "None of these places match the requested phrase"
    state = {
        "requested_place": query,
        "user_region": _region_hint_for_coord(near) if near else "",
        "candidates": criteria,
    }
    question = {
        "type": "choice",
        "instructions": "Which NAVER Map candidate best matches `requested_place`?",
        "criteria": criteria,
    }
    try:
        result = decision_model.decide(
            state,
            {"best_place": question},
            timeout=2.0,
        )
    except Exception:
        return None
    if result is None:
        return None
    choice = result.choice("best_place", "")
    if not choice.startswith("place_"):
        return None
    probability = result.choice_probability("best_place", choice)
    if probability and probability < 0.25:
        return None
    try:
        index = int(choice.split("_", 1)[1])
    except (ValueError, IndexError):
        return None
    if index < 0 or index >= len(top):
        return None
    return top[index]


def _ai_pick_naver_place(
    phrase: str,
    query: str,
    candidates: list[dict[str, Any]],
    near: tuple[float, float] | None = None,
) -> dict[str, Any] | None:
    """Ask the LLM which NAVER candidate matches the user's phrase."""
    if not candidates:
        return None
    try:
        from backend.agent import place_ai
    except Exception:
        return None
    if not place_ai.is_enabled():
        return None
    try:
        picked = place_ai.pick_candidate(
            phrase,
            query=query,
            candidates=candidates,
            near_label=region_label_for_coord(near) if near else "",
        )
    except Exception:
        return None
    if not isinstance(picked, dict):
        return None
    try:
        index = int(picked.get("index"))
    except (TypeError, ValueError):
        return None
    if index < 0 or index >= len(candidates[:8]):
        return None
    confidence = float(picked.get("confidence") or 0.0)
    if confidence and confidence < 0.35:
        return None
    return candidates[index]


def resolve_naver_place(
    name: str | None,
    near: tuple[float, float] | None = None,
    search_query: str | None = None,
) -> dict[str, Any] | None:
    """Resolve a typed place phrase to an actual NAVER Map place record.

    The phrase may be vague or abbreviated ("공주대 천안캠", "우리 학교").
    When deterministic name matching is not exact, the OpenGateway chat model
    turns it into a concrete NAVER search query and/or selects the best
    candidate among places that actually exist on NAVER Map.
    """
    cleaned = (name or "").strip()
    if not cleaned or not place_validation_active():
        return None
    if is_area_only_name(cleaned):
        return None
    ai_query = str(search_query or "").strip()

    def _best_of(combined: list[dict[str, Any]], query: str) -> tuple[Any, int]:
        ranked = _rank_naver_place_candidates(query, combined, near)
        if not ranked:
            return None, 0
        return ranked[0], -ranked[0][0]

    candidates = _cached_naver_places(cleaned, limit=40)
    match_query = ai_query or cleaned
    if ai_query and ai_query != cleaned:
        ai_candidates = _cached_naver_places(ai_query, limit=40)
        candidates = _merge_places(ai_candidates, candidates)
    best, best_score = _best_of(candidates, match_query)

    # Nationwide chains can return distant branches first; re-query with the
    # user's city before involving the model.
    if best is not None and near is not None and best[4] > 20.0:
        region = _region_hint_for_coord(near)
        if region and _normalized_place_name(region) not in _normalized_place_name(match_query):
            more = _cached_naver_places(f"{match_query} {region}", limit=40)
            if more:
                candidates = _merge_places(more, candidates)
                region_best, region_score = _best_of(candidates, match_query)
                if region_score > best_score:
                    best, best_score = region_best, region_score

    # Exact/official-name match: no model call needed.
    if best is not None and best_score >= 900:
        return best[3]

    # Ask the model to turn vague/abbreviated phrasing into a concrete NAVER
    # query, then search NAVER with that query first.
    if not ai_query:
        ai_query = _place_ai_query(cleaned, near)
        if ai_query and ai_query != cleaned:
            ai_candidates = _cached_naver_places(ai_query, limit=40)
            candidates = _merge_places(ai_candidates, candidates)
            match_query = ai_query
            best, best_score = _best_of(candidates, match_query)
            if best is not None and best_score >= 900:
                return best[3]

    # Still ambiguous or names differ from the typed phrase: let the model
    # pick among the real NAVER candidates.
    picked = _ai_pick_naver_place(
        cleaned,
        match_query,
        candidates,
        near,
    )
    if picked is not None:
        return picked

    # Secondary fallback: typed decision model (OpenGateway Decisions API).
    picked_dm = _decision_pick_naver_place(cleaned, candidates, near)
    if picked_dm is not None:
        return picked_dm
    if best is not None and best_score > 0:
        q_norm = _normalized_place_name(cleaned)
        b_name = _normalized_place_name(str(best[3].get("name") or ""))
        b_cat = _normalized_place_name(str(best[3].get("category") or ""))
        wants_aux = any(k in q_norm for k in _AUX_FACILITY_KEYWORDS)
        if (
            not wants_aux
            and candidates
            and any(k in b_name or k in b_cat for k in _AUX_FACILITY_KEYWORDS)
        ):
            top = candidates[0]
            t_name = _normalized_place_name(str(top.get("name") or ""))
            t_cat = _normalized_place_name(str(top.get("category") or ""))
            if not any(k in t_name or k in t_cat for k in _AUX_FACILITY_KEYWORDS):
                return top
        return best[3]
    return None


def _naver_directions(
    origin_label: str,
    dest_label: str,
    origin_coord: tuple[float, float],
    dest_coord: tuple[float, float],
    mode: str,
    client: httpx.Client,
) -> dict[str, Any]:
    naver_opt = "tracomfort" if mode == "TRANSIT" else "trafast"
    response = client.get(
        _DIRECTIONS_URL,
        params={
            "start": f"{origin_coord[1]},{origin_coord[0]}",
            "goal": f"{dest_coord[1]},{dest_coord[0]}",
            "option": naver_opt,
        },
        headers=_ncp_headers(),
    )
    response.raise_for_status()
    payload = response.json()
    route = payload.get("route") or {}
    best: dict[str, Any] | None = None
    opt_order = ("tracomfort", "traoptimal", "trafast") if mode == "TRANSIT" else ("trafast", "traoptimal", "tracomfort")
    for option in opt_order:
        candidates = route.get(option)
        if candidates:
            best = candidates[0]
            break
    if best is None:
        raise ValueError("NCP directions returned no route")

    summary = best.get("summary") or {}
    driving_minutes = float(summary.get("duration", 0)) / 60000.0
    distance_km = float(summary.get("distance", 0)) / 1000.0
    taxi_fare = int(summary.get("taxiFare") or 0)
    toll_fare = int(summary.get("tollFare") or 0)
    minutes = (
        int(round(driving_minutes * 1.8 + 8))
        if mode == "TRANSIT"
        else int(round(driving_minutes))
    )

    guide_steps: list[dict[str, Any]] = []
    for g in (best.get("guide") or [])[:5]:
        instr = str(g.get("instructions") or "").strip()
        if instr:
            guide_steps.append(
                {
                    "instructions": instr,
                    "distance_m": int(g.get("distance") or 0),
                    "duration_min": max(1, int(round(float(g.get("duration") or 0) / 60000.0))),
                    "point_index": int(g.get("pointIndex") or 0),
                }
            )

    path: list[list[float]] = []
    for point in best.get("path") or []:
        if len(point) >= 2:
            path.append([round(float(point[1]), 6), round(float(point[0]), 6)])
    return _route_result(
        origin_label,
        dest_label,
        origin_coord,
        dest_coord,
        minutes,
        distance_km,
        mode,
        "naver_live",
        path,
        taxi_fare=taxi_fare,
        toll_fare=toll_fare,
        guide_steps=guide_steps,
    )


def _live_route(
    origin: str,
    destination: str,
    mode: str,
) -> dict[str, Any]:
    origin_label = resolve_location_name(origin) or origin.strip()
    dest_label = resolve_location_name(destination) or destination.strip()

    with _client() as client:
        origin_coord = get_location_coord(origin_label) or _geocode(origin_label, client)
        dest_coord = get_location_coord(dest_label) or _geocode(dest_label, client)
        return _naver_directions(
            origin_label, dest_label, origin_coord, dest_coord, mode, client
        )


def _osrm_route(
    origin_label: str,
    dest_label: str,
    origin_coord: tuple[float, float],
    dest_coord: tuple[float, float],
    mode: str,
) -> dict[str, Any]:
    with _client() as client:
        response = client.get(
            f"{settings.OSRM_BASE_URL}/route/v1/driving/"
            f"{origin_coord[1]},{origin_coord[0]};{dest_coord[1]},{dest_coord[0]}",
            params={
                "overview": "full",
                "geometries": "geojson",
                "steps": "false",
                "alternatives": "false",
            },
        )
        response.raise_for_status()
        payload = response.json()

    routes = payload.get("routes") or []
    if not routes:
        raise ValueError("OSRM returned no route")
    best = routes[0]
    driving_minutes = float(best.get("duration", 0)) / 60.0
    distance_km = float(best.get("distance", 0)) / 1000.0
    minutes = (
        int(round(driving_minutes * 1.8 + 8))
        if mode == "TRANSIT"
        else int(round(driving_minutes))
    )
    coordinates = ((best.get("geometry") or {}).get("coordinates")) or []
    path = [
        [round(float(point[1]), 6), round(float(point[0]), 6)]
        for point in coordinates
        if len(point) >= 2
    ]
    return _route_result(
        origin_label,
        dest_label,
        origin_coord,
        dest_coord,
        minutes,
        distance_km,
        mode,
        "osrm_live",
        path,
    )


def calculate_walk_route(
    origin_coord: tuple[float, float],
    dest_coord: tuple[float, float],
    origin_label: str = "현재 위치",
    dest_label: str = "목적지",
) -> dict[str, Any]:
    """Calculate real pedestrian street polyline and walking time (~4.2 km/h)."""
    if settings.ROUTING_MODE != "mock" and _network_available():
        try:
            with _client() as client:
                resp = client.get(
                    f"{settings.OSRM_BASE_URL}/route/v1/foot/"
                    f"{origin_coord[1]},{origin_coord[0]};{dest_coord[1]},{dest_coord[0]}",
                    params={
                        "overview": "full",
                        "geometries": "geojson",
                        "steps": "false",
                        "alternatives": "false",
                    },
                )
                resp.raise_for_status()
                routes = (resp.json().get("routes") or [])
                if routes:
                    best = routes[0]
                    dist_km = float(best.get("distance", 0)) / 1000.0
                    walk_mins = max(1, int(round(dist_km / 4.2 * 60.0)))
                    coords = (best.get("geometry") or {}).get("coordinates") or []
                    path = [
                        [round(float(pt[1]), 6), round(float(pt[0]), 6)]
                        for pt in coords
                        if len(pt) >= 2
                    ]
                    return _route_result(
                        origin_label,
                        dest_label,
                        origin_coord,
                        dest_coord,
                        walk_mins,
                        dist_km,
                        "WALK",
                        "osrm_foot",
                        path,
                    )
        except Exception:
            pass
    dist_km = _haversine_km(origin_coord, dest_coord) * 1.25
    walk_mins = max(1, int(round(dist_km / 4.2 * 60.0)))
    return _route_result(
        origin_label,
        dest_label,
        origin_coord,
        dest_coord,
        walk_mins,
        dist_km,
        "WALK",
        "mock_walk",
    )


def reverse_geocode_naver(lat: float, lng: float) -> str:
    """Resolve (lat, lng) into a readable Korean address/place name using Naver Reverse Geocoding."""
    key = (round(float(lat), 4), round(float(lng), 4))
    if key in _REV_GEOCODE_CACHE:
        return _REV_GEOCODE_CACHE[key]
    if not settings.has_ncp_key or not _network_available():
        return "현재 위치"
    try:
        with _client() as client:
            resp = client.get(
                _REVERSE_GEOCODE_URL,
                params={
                    "coords": f"{lng},{lat}",
                    "output": "json",
                    "orders": "roadaddr,addr,admcode",
                },
                headers=_ncp_headers(),
            )
            resp.raise_for_status()
            payload = resp.json()
        results = payload.get("results") or []
        if not results:
            return "현재 위치"
        first = results[0]
        region = first.get("region") or {}
        area2 = ((region.get("area2") or {}).get("name") or "").strip()
        area3 = ((region.get("area3") or {}).get("name") or "").strip()
        land = first.get("land") or {}
        road_name = (land.get("name") or "").strip()
        num1 = (land.get("number1") or "").strip()
        num2 = (land.get("number2") or "").strip()
        bld = ((land.get("addition0") or {}).get("value") or "").strip()

        parts = [p for p in (area2, area3) if p]
        if road_name:
            num = f"{num1}-{num2}" if num2 else num1
            parts.append(f"{road_name} {num}".strip())
        elif num1:
            num = f"{num1}-{num2}" if num2 else num1
            parts.append(num)
        if bld and bld not in " ".join(parts):
            parts.append(bld)
        resolved = " ".join(parts).strip() or "현재 위치"
        _REV_GEOCODE_CACHE[key] = resolved
        return resolved
    except Exception:
        return "현재 위치"


def calculate_naver_route(
    origin: str,
    destination: str,
    mode: str = "TRANSIT",
) -> dict[str, Any]:
    """Return a route between two locations, live when configured, else deterministic mock."""
    resolved_mode = normalize_mode(mode)
    origin_label = resolve_location_name(origin) or origin.strip()
    dest_label = resolve_location_name(destination) or destination.strip()

    if settings.uses_naver_routing:
        try:
            return _live_route(origin, destination, resolved_mode)
        except Exception:
            pass

    if settings.uses_osrm_routing and _network_available():
        try:
            with _client() as client:
                origin_coord = get_location_coord(origin_label) or _geocode_osm(
                    origin_label, client
                )
                dest_coord = get_location_coord(dest_label) or _geocode_osm(
                    dest_label, client
                )
            return _osrm_route(
                origin_label, dest_label, origin_coord, dest_coord, resolved_mode
            )
        except Exception:
            pass

    return _mock_route(origin, destination, resolved_mode)


def calculate_route_from_coord(
    origin_coord: tuple[float, float],
    destination: str,
    mode: str = "TRANSIT",
    origin_label: str = "현재 위치",
) -> dict[str, Any]:
    """Route from a live GPS coordinate to a named destination."""
    resolved_mode = normalize_mode(mode)
    dest_label = resolve_location_name(destination) or destination.strip()

    if settings.ROUTING_MODE == "mock" or not (
        settings.uses_naver_routing or settings.uses_osrm_routing
    ):
        return _mock_route(
            origin_label,
            destination,
            resolved_mode,
            origin_coord=origin_coord,
            origin_label=origin_label,
        )

    if not _network_available():
        return _mock_route(
            origin_label,
            destination,
            resolved_mode,
            origin_coord=origin_coord,
            origin_label=origin_label,
        )

    dest_coord: tuple[float, float] | None = None
    if settings.uses_naver_routing:
        try:
            with _client() as client:
                dest_coord = get_location_coord(dest_label) or _geocode(
                    dest_label, client
                )
                return _naver_directions(
                    origin_label,
                    dest_label,
                    origin_coord,
                    dest_coord,
                    resolved_mode,
                    client,
                )
        except Exception:
            pass

    if _network_available():
        try:
            if dest_coord is None:
                with _client() as client:
                    dest_coord = get_location_coord(dest_label) or _geocode_osm(
                        dest_label, client
                    )
            return _osrm_route(
                origin_label, dest_label, origin_coord, dest_coord, resolved_mode
            )
        except Exception:
            pass

    return _mock_route(
        origin_label,
        destination,
        resolved_mode,
        origin_coord=origin_coord,
        origin_label=origin_label,
    )


def _guidance_dt(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if "T" not in raw and ":" in raw:
        today = datetime.now(_KST).strftime("%Y-%m-%d")
        raw = f"{today}T{raw}"
    return _naver_dt(raw)


def build_transit_guidance(
    block: dict[str, Any],
    user_location: dict[str, Any] | None,
    now_kst: datetime | None = None,
) -> dict[str, Any] | None:
    """Build a location-aware bus boarding nudge for an active travel block."""
    if not block or block.get("flexibility") != "TRAVEL" or block.get("status") == "CANCELED":
        return None
    plan = block.get("travel_plan") or {}
    if plan.get("mode") != "TRANSIT":
        return None
    legs = plan.get("legs") or []
    if not isinstance(legs, list):
        return None
    bus_legs = [leg for leg in legs if isinstance(leg, dict) and leg.get("type") == "bus"]
    if not bus_legs:
        return None
    bus_leg = bus_legs[0]

    if now_kst is None:
        now_aware = datetime.now(_KST)
    elif now_kst.tzinfo is None:
        now_aware = now_kst.replace(tzinfo=_KST)
    else:
        now_aware = now_kst.astimezone(_KST)
    now = now_aware.replace(tzinfo=None)

    plan_start = _guidance_dt(plan.get("start_at") or block.get("start_time"))
    plan_end = _guidance_dt(plan.get("end_at") or block.get("end_time"))
    board_dt = _guidance_dt(bus_leg.get("start_at"))
    alight_dt = _guidance_dt(bus_leg.get("end_at"))
    if plan_start is None or board_dt is None:
        return None

    window_start = plan_start - timedelta(minutes=10)
    if now < window_start:
        return None
    if now > board_dt + timedelta(minutes=3):
        if alight_dt is not None and now <= alight_dt + timedelta(minutes=2):
            status = "ON_BUS"
        else:
            return None
    else:
        status = "GO_NOW"

    loc = user_location or {}
    loc_label = str(loc.get("label") or "현재 위치").strip() or "현재 위치"
    current_coord: tuple[float, float] | None = None
    try:
        if loc.get("lat") is not None and loc.get("lng") is not None:
            current_coord = (float(loc["lat"]), float(loc["lng"]))
    except (TypeError, ValueError):
        current_coord = None

    boarding_stop = str(bus_leg.get("boarding_stop") or plan.get("boarding_stop") or bus_leg.get("from") or "정류장")
    alighting_stop = str(bus_leg.get("alighting_stop") or plan.get("alighting_stop") or bus_leg.get("to") or "하차 정류장")
    line = str(bus_leg.get("line") or plan.get("primary_line") or "버스")
    boarding_code = str(bus_leg.get("boarding_code") or "")
    alighting_code = str(bus_leg.get("alighting_code") or "")
    destination = str(plan.get("destination") or block.get("location_name") or "")

    boarding_coord: tuple[float, float] | None = None
    raw_board_coord = bus_leg.get("boarding_coord") or plan.get("origin_coord")
    if isinstance(raw_board_coord, dict):
        try:
            if raw_board_coord.get("lat") is not None and raw_board_coord.get("lng") is not None:
                boarding_coord = (float(raw_board_coord["lat"]), float(raw_board_coord["lng"]))
        except (TypeError, ValueError):
            boarding_coord = None
    if boarding_coord is None:
        boarding_coord = get_location_coord(str(plan.get("origin") or ""))

    distance_km: float | None = None
    walk_minutes: int | None = None
    walk_distance_m: int | None = None
    is_at_stop = False
    if current_coord is not None and boarding_coord is not None:
        distance_km = _haversine_km(current_coord, boarding_coord)
        walk_distance_m = int(round(distance_km * 1000 * 1.25))
        walk_minutes = 0 if distance_km <= 0.12 else max(1, int(round(distance_km * 1.25 / 4.2 * 60.0)))
        is_at_stop = distance_km <= 0.18

    minutes_until_board = int(round((board_dt - now).total_seconds() / 60.0))
    is_tight = bool(
        walk_minutes is not None
        and status != "ON_BUS"
        and minutes_until_board < walk_minutes + 1
    )

    if status == "ON_BUS":
        message = (
            f"지금 {line} 버스 탑승 중이에요. "
            f"{alight_dt.strftime('%H:%M') if alight_dt else '곧'}에 {alighting_stop}에서 내려 "
            f"{destination or '목적지'}까지 이동하세요."
        )
    elif now >= board_dt - timedelta(minutes=4) and is_at_stop:
        status = "AT_STOP"
        message = (
            f"지금 {boarding_stop} 정류장 근처에 있어요. "
            f"{board_dt.strftime('%H:%M')} {line} 버스에 타서 "
            f"{alighting_stop}에서 {alight_dt.strftime('%H:%M') if alight_dt else ''}에 내리세요."
        )
    elif is_tight:
        status = "TIGHT"
        taxi_note = ""
        if plan.get("taxi_minutes"):
            taxi_note = f" 서둘러 출발하거나 택시(약 {int(plan.get('taxi_minutes') or 0)}분)를 이용하세요."
        walk_note = (
            f"현재 위치({loc_label})에서 {boarding_stop}까지 도보 약 {walk_minutes}분이 걸려"
            if walk_minutes is not None
            else f"현재 위치({loc_label}) 기준으로"
        )
        message = (
            f"{walk_note} {board_dt.strftime('%H:%M')} {line} 버스({boarding_stop} 승차)를 놓칠 수 있어요."
            f"{taxi_note}"
        )
    elif is_at_stop or walk_minutes == 0:
        spare = max(0, minutes_until_board)
        message = (
            f"현재 {boarding_stop} 정류장 근처에 있어요. "
            f"{board_dt.strftime('%H:%M')} {line} 버스 승차 후 "
            f"{alight_dt.strftime('%H:%M') if alight_dt else ''} {alighting_stop} 하차하세요. "
            f"탑승까지 {spare}분 남았어요."
        )
    else:
        if walk_minutes is not None:
            spare = max(0, minutes_until_board - walk_minutes)
            message = (
                f"지금 {loc_label}에서 출발하면 {boarding_stop}까지 도보 약 {walk_minutes}분. "
                f"{board_dt.strftime('%H:%M')} {line} 버스 승차 후 "
                f"{alight_dt.strftime('%H:%M') if alight_dt else ''} {alighting_stop} 하차, "
                f"{spare}분 여유가 있어요."
            )
        else:
            message = (
                f"지금 {loc_label} 기준으로 출발하면 {board_dt.strftime('%H:%M')} "
                f"{line} 버스({boarding_stop} 승차 → {alighting_stop} 하차)를 탈 수 있어요."
            )

    return {
        "status": status,
        "message": message,
        "travel_id": str(block.get("id") or ""),
        "title": str(block.get("title") or ""),
        "origin": str(plan.get("origin") or ""),
        "destination": destination,
        "line": line,
        "boarding_stop": boarding_stop,
        "boarding_code": boarding_code,
        "alighting_stop": alighting_stop,
        "alighting_code": alighting_code,
        "boarding_at": _iso_naive(board_dt),
        "boarding_time": board_dt.strftime("%H:%M"),
        "alighting_at": _iso_naive(alight_dt),
        "alighting_time": alight_dt.strftime("%H:%M") if alight_dt else "",
        "plan_start_at": _iso_naive(plan_start),
        "plan_end_at": _iso_naive(plan_end),
        "current_location": loc_label,
        "distance_m": walk_distance_m,
        "walk_minutes": walk_minutes,
        "is_at_stop": is_at_stop,
        "is_tight": is_tight,
        "minutes_until_board": minutes_until_board,
        "taxi_minutes": int(plan.get("taxi_minutes") or 0),
        "source": str(plan.get("source") or ""),
    }


def active_transit_guidance(
    blocks: list[dict[str, Any]],
    user_location: dict[str, Any] | None,
    now_kst: datetime | None = None,
) -> dict[str, Any] | None:
    candidates: list[tuple[datetime, dict[str, Any]]] = []
    for block in blocks or []:
        guidance = build_transit_guidance(block, user_location, now_kst)
        if not guidance:
            continue
        board_dt = _guidance_dt(guidance.get("boarding_at")) or datetime.max
        candidates.append((board_dt, guidance))
    if not candidates:
        return None
    priority = {"ON_BUS": 0, "AT_STOP": 0, "TIGHT": 0, "GO_NOW": 1}
    candidates.sort(
        key=lambda item: (
            priority.get(str(item[1].get("status")), 2),
            item[0],
        )
    )
    return candidates[0][1]
