"""External signal API: manual weather/transit refresh and status."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from backend import db, external_signals

router = APIRouter()


@router.post("/api/signals/refresh")
async def api_signals_refresh(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    result = external_signals.refresh_external_signals(force=bool(body.get("force", True)))
    processed = None
    if result["weather"].get("enqueued") or result["transit"].get("enqueued"):
        from backend.main import _process_hooks_now

        processed = _process_hooks_now()
    return {"ok": True, "result": result, "processed": processed}


@router.get("/api/signals/status")
def api_signals_status() -> dict[str, Any]:
    raw = db.get_device_state("external_signals_state")
    state = raw if isinstance(raw, dict) else {}
    weather_last = state.get("weather_last") if isinstance(state.get("weather_last"), dict) else {}
    condition = str(weather_last.get("condition") or "")
    summary_map = {"rain": "강수 주의", "temp": "기온 주의", "clear": "맑음"}
    checked_at = str(
        state.get("weather_checked_at") or state.get("transit_checked_at") or ""
    )
    return {
        "ok": True,
        "state": state,
        "interval_minutes": external_signals.settings.EXTERNAL_SIGNALS_INTERVAL_MINUTES,
        "last_checked_at": checked_at,
        "weather": {
            "checked_at": str(state.get("weather_checked_at") or ""),
            "condition": condition,
            "summary": summary_map.get(condition, ""),
        },
    }
