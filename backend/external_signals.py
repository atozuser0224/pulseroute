"""External context sensors: weather advisories and transit delay triggers.

Signals are cheap to collect (throttled, deterministic thresholds). They only
enqueue durable hook events; the weather-watch / transit-watch agent packs decide
whether an event becomes user-visible.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Callable

import httpx

from backend import db, hooks_store, routing
from backend.config import settings

LOGGER = logging.getLogger("pulseroute.signals")

_STATE_KEY = "external_signals_state"


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(str(value)[:19].replace("Z", ""))


def _load_state() -> dict[str, Any]:
    state = db.get_device_state(_STATE_KEY)
    return dict(state) if isinstance(state, dict) else {}


def _save_state(state: dict[str, Any]) -> None:
    db.set_device_state(_STATE_KEY, state)


def _fetch_weather_open_meteo(lat: float, lng: float) -> dict[str, Any]:
    response = httpx.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat,
            "longitude": lng,
            "current": "temperature_2m,precipitation,weather_code",
            "hourly": "precipitation_probability",
            "forecast_days": 1,
            "timezone": "Asia/Seoul",
        },
        timeout=6.0,
    )
    response.raise_for_status()
    return response.json()


def normalize_weather(raw: dict[str, Any]) -> dict[str, Any]:
    """Turn an Open-Meteo-style payload into the compact sensor snapshot."""
    current = raw.get("current") or {}
    raw_temp = current.get("temperature_2m")
    try:
        temp_c = float(raw_temp) if raw_temp is not None else None
    except (TypeError, ValueError):
        temp_c = None
    try:
        precipitation = float(current.get("precipitation") or 0)
    except (TypeError, ValueError):
        precipitation = 0.0
    probs = (raw.get("hourly") or {}).get("precipitation_probability") or [0]
    rain_prob = 0
    for value in probs[:12]:
        try:
            rain_prob = max(rain_prob, int(value or 0))
        except (TypeError, ValueError):
            continue
    umbrella = precipitation > 0 or rain_prob >= 60
    extreme = temp_c is not None and (temp_c <= 0 or temp_c >= 33)
    return {
        "temp_c": temp_c,
        "precipitation": precipitation,
        "rain_prob": rain_prob,
        "umbrella": umbrella,
        "extreme": extreme,
    }


def _upcoming_events(now: datetime, hours: float = 24.0) -> list[dict[str, Any]]:
    horizon = now + timedelta(hours=hours)
    events: list[dict[str, Any]] = []
    for block in db.get_schedule():
        if block.get("flexibility") == "TRAVEL":
            continue
        if str(block.get("status") or "").upper() in {"CANCELED", "COMPLETED"}:
            continue
        try:
            start = _parse_dt(str(block.get("start_time") or ""))
        except Exception:
            continue
        if now <= start <= horizon:
            events.append(block)
    events.sort(key=lambda b: str(b.get("start_time") or ""))
    return events


def refresh_weather_signals(
    *,
    now: datetime | None = None,
    fetcher: Callable[[float, float], dict[str, Any]] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    current = (now or datetime.now()).replace(microsecond=0)
    state = _load_state()
    interval = timedelta(minutes=max(1.0, float(settings.EXTERNAL_SIGNALS_INTERVAL_MINUTES)))
    last_raw = str(state.get("weather_checked_at") or "")
    if not force and last_raw:
        try:
            if current - _parse_dt(last_raw) < interval:
                return {"checked": False, "enqueued": False, "reason": "throttled"}
        except Exception:
            pass

    events = _upcoming_events(current)
    state["weather_checked_at"] = current.strftime("%Y-%m-%dT%H:%M:%S")
    if not events:
        _save_state(state)
        return {"checked": True, "enqueued": False, "reason": "no upcoming events"}

    if fetcher is None and settings.ROUTING_MODE == "mock":
        _save_state(state)
        return {"checked": True, "enqueued": False, "reason": "mock_routing"}
    loc = db.get_device_location() or {}
    lat = float(loc.get("lat") or 36.8358)
    lng = float(loc.get("lng") or 127.1476)
    label = str(loc.get("label") or "현재 위치")
    try:
        raw = (fetcher or _fetch_weather_open_meteo)(lat, lng)
        snapshot = normalize_weather(raw if isinstance(raw, dict) else {})
    except Exception as exc:
        state["weather_last_error"] = f"{type(exc).__name__}: {exc}"
        _save_state(state)
        return {"checked": True, "enqueued": False, "error": state["weather_last_error"]}

    condition = "rain" if snapshot["umbrella"] else ("temp" if snapshot["extreme"] else "clear")
    payload = {
        "label": label,
        "date": current.strftime("%Y-%m-%d"),
        "temp_c": snapshot["temp_c"],
        "rain_prob": snapshot["rain_prob"],
        "umbrella": snapshot["umbrella"],
        "extreme": snapshot["extreme"],
    }
    event = hooks_store.enqueue_hook_event(
        event_type="external.weather.alert",
        payload=payload,
        source="weather_sensor",
        dedupe_key=f"weather:{payload['date']}:{label}:{condition}",
    )
    state["weather_last"] = {**snapshot, "condition": condition, "label": label}
    _save_state(state)
    return {
        "checked": True,
        "enqueued": not event.get("duplicate"),
        "duplicate": bool(event.get("duplicate")),
        "event_id": event.get("id", ""),
        "snapshot": snapshot,
    }


def refresh_transit_signals(
    *,
    now: datetime | None = None,
    force: bool = False,
    route_fn: Callable[[str, str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    current = (now or datetime.now()).replace(microsecond=0)
    state = _load_state()
    interval = timedelta(minutes=max(1.0, float(settings.EXTERNAL_SIGNALS_INTERVAL_MINUTES)))
    last_raw = str(state.get("transit_checked_at") or "")
    if not force and last_raw:
        try:
            if current - _parse_dt(last_raw) < interval:
                return {"checked": False, "enqueued": 0, "reason": "throttled"}
        except Exception:
            pass
    state["transit_checked_at"] = current.strftime("%Y-%m-%dT%H:%M:%S")

    blocks = db.get_schedule()
    travel_by_id = {
        str(b.get("id")): b for b in blocks if b.get("flexibility") == "TRAVEL"
    }
    profile = db.get_active_profile() or {}
    mode = routing.normalize_mode(profile.get("preferred_transport") or "TRANSIT")
    lookup = route_fn or (
        lambda origin, destination, transport: routing.calculate_naver_route(
            origin, destination, transport
        )
    )
    enqueued: list[dict[str, Any]] = []
    for target in _upcoming_events(current, hours=4.0):
        travel = travel_by_id.get(f"blk_travel_{target.get('id')}")
        if travel is None:
            continue
        plan = travel.get("travel_plan") or {}
        try:
            planned = int(plan.get("duration_minutes") or 0)
        except (TypeError, ValueError):
            planned = 0
        if planned <= 0:
            try:
                planned = max(
                    1,
                    int(
                        (
                            _parse_dt(str(travel.get("end_time")))
                            - _parse_dt(str(travel.get("start_time")))
                        ).total_seconds()
                        / 60.0
                    ),
                )
            except Exception:
                continue
        origin = str(plan.get("origin") or "").strip()
        destination = str(plan.get("destination") or target.get("location_name") or "").strip()
        if not origin or not destination:
            route_name = str(travel.get("location_name") or "")
            if "→" in route_name:
                origin, destination = [part.strip() for part in route_name.split("→", 1)]
        if not origin or not destination:
            continue
        try:
            fresh = lookup(origin, destination, mode) or {}
            current_minutes = int(fresh.get("duration_minutes") or 0)
        except Exception as exc:
            LOGGER.warning("transit signal route failed: %s", exc)
            continue
        delay = current_minutes - planned
        if delay < 10:
            continue
        bucket = delay // 10
        event = hooks_store.enqueue_hook_event(
            event_type="external.transit.alert",
            payload={
                "event_id": target.get("id"),
                "title": target.get("title"),
                "origin": origin,
                "destination": destination,
                "planned_minutes": planned,
                "current_minutes": current_minutes,
                "delay_minutes": delay,
            },
            source="transit_sensor",
            dedupe_key=f"transit:{current.strftime('%Y-%m-%d')}:{target.get('id')}:{bucket}",
        )
        if not event.get("duplicate"):
            enqueued.append(event)
    _save_state(state)
    return {"checked": True, "enqueued": len(enqueued), "events": enqueued}


def refresh_external_signals(
    *,
    now: datetime | None = None,
    force: bool = False,
    weather_fetcher: Callable[[float, float], dict[str, Any]] | None = None,
    route_fn: Callable[[str, str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Collect weather + transit signals; failures are isolated per signal."""
    current = (now or datetime.now()).replace(microsecond=0)
    weather = refresh_weather_signals(now=current, fetcher=weather_fetcher, force=force)
    transit = refresh_transit_signals(now=current, force=force, route_fn=route_fn)
    return {"ok": True, "weather": weather, "transit": transit}
