"""FastAPI REST and SSE server for PulseRoute."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend import adherence, automation, calendar_sync, db, events, external_signals, habits, hooks_store, people_graph, phone_agent, phone_use, room_memory, routing, scheduler, tracer
from backend.agent import decision_model, onboarding
from backend.agent.deep_agent import stream_pi_chat
from backend.agent_core import notifications, runtime
from backend.agent_core.notifications import parse_toss_notification as _parse_toss_notification
from backend.routers import (
    agent_packs as agent_packs_router,
    calendar as calendar_router,
    observability as observability_router,
    push as push_router,
    signals as signals_router,
    teams as teams_router,
)
from backend.config import settings
from backend.schemas import (
    AuthLoginRequest,
    AuthRegisterRequest,
    ChatStreamRequest,
    DeviceLocationIn,
    GoogleAuthRequest,
    NotificationIn,
    OnboardingStartRequest,
    PhoneAgentStepRequest,
    PhoneUseResultRequest,
    PhoneUseTaskCreate,
    ProfileSelectRequest,
    RejectDecisionRequest,
    RoomRelationshipUpdate,
    ScheduleBlockCreate,
    ScheduleBlockUpdate,
    UserSettingsUpdate,
)


LOGGER = logging.getLogger("pulseroute.automation")

APP_VERSION = os.getenv("APP_VERSION", "1.1.0")
_PROCESS_STARTED_AT = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
_TOKEN_QUERY_RE = re.compile(r"([?&]token=)[^&\s\"']+", re.IGNORECASE)


class _SecretRedactionFilter(logging.Filter):
    """Redact SSE/query tokens before uvicorn or app logs are written."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = _TOKEN_QUERY_RE.sub(r"\1***", message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


_redaction_filter = _SecretRedactionFilter()
for _logger_name in (
    "",
    "uvicorn",
    "uvicorn.access",
    "uvicorn.error",
    "pulseroute.automation",
    "pulseroute.notifications",
):
    logging.getLogger(_logger_name).addFilter(_redaction_filter)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    try:
        db.run_maintenance()
        for _user in hooks_store.list_auth_users():
            _tok = db.set_current_user_id(_user["id"])
            try:
                db.run_maintenance()
            finally:
                db.reset_current_user_id(_tok)
    except Exception:
        LOGGER.exception("startup maintenance failed")
    _ensure_initial_travel_plans()
    events.bind_loop(asyncio.get_running_loop())
    daemon_task: asyncio.Task | None = None
    if settings.AUTOMATION_ENABLED and settings.EMBEDDED_DAEMON:
        daemon_task = asyncio.create_task(_automation_daemon())
    try:
        yield
    finally:
        if daemon_task is not None:
            daemon_task.cancel()
            with suppress(asyncio.CancelledError):
                await daemon_task


app = FastAPI(title="PulseRoute API", version="1.0.0", lifespan=lifespan)

# Register the guard first: Starlette's later context middleware wraps it and
# resolves the current user before this guard checks authentication.
@app.middleware("http")
async def auth_guard_middleware(request: Request, call_next):
    path = request.url.path
    is_public = (
        (request.method == "GET" and path in {"/api/health", "/api/health/ready"})
        or path.startswith("/api/auth/")
        or path.startswith("/api/share/")
        or request.method == "OPTIONS"
    )
    supplied_hook_secret = request.headers.get("X-Hook-Secret", "").encode("utf-8")
    configured_hook_secret = settings.HOOK_SHARED_SECRET.encode("utf-8")
    hook_secret_ok = (
        path == "/api/hooks/trigger"
        and bool(configured_hook_secret)
        and hmac.compare_digest(supplied_hook_secret, configured_hook_secret)
    )
    if path == "/api/hooks/trigger" and configured_hook_secret and not hook_secret_ok:
        return JSONResponse(status_code=401, content={"detail": "Invalid hook secret"})
    if (
        settings.AUTH_REQUIRED
        and path.startswith("/api/")
        and not is_public
        and not hook_secret_ok
        and db.get_current_user_id() is None
    ):
        return JSONResponse(status_code=401, content={"detail": "Authentication required"})
    return await call_next(request)


@app.middleware("http")
async def multi_user_context_middleware(request: Request, call_next):
    token = ""
    auth_hdr = request.headers.get("authorization") or ""
    if auth_hdr.lower().startswith("bearer "):
        token = auth_hdr[7:].strip()
    if not token:
        token = (request.cookies.get("pulseroute_token") or "").strip()
    if not token and request.url.path == "/api/events":
        token = (request.query_params.get("token") or "").strip()
    user = db.get_user_by_token(token) if token else None
    ctx_tok = db.set_current_user_id(user["id"] if user else None)
    try:
        return await call_next(request)
    finally:
        db.reset_current_user_id(ctx_tok)

settings.FRONTEND_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(settings.FRONTEND_DIR)), name="static")
for _module_router in (
    observability_router,
    calendar_router,
    signals_router,
    agent_packs_router,
    push_router,
    teams_router,
):
    app.include_router(_module_router.router)


def _load_scenarios() -> list[dict[str, Any]]:
    path = settings.DATA_DIR / "scenarios.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _coerce_local_datetime(date_str: str, raw: str) -> str:
    cleaned = str(raw or "").strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="시간 값이 비어 있습니다.")
    if "T" in cleaned:
        try:
            parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"잘못된 시간 형식: {raw}") from exc
        return parsed.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
    parts = cleaned.split(":")
    if len(parts) < 2:
        raise HTTPException(status_code=400, detail=f"HH:MM 형식이 필요합니다: {raw}")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"잘못된 시간 형식: {raw}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise HTTPException(status_code=400, detail=f"시간 범위를 벗어났습니다: {raw}")
    return f"{date_str}T{hour:02d}:{minute:02d}:00"


def _place_bias_coord() -> tuple[float, float] | None:
    """Prefer the live user location, then the active campus region, for NAVER place ranking."""
    loc = db.get_device_location()
    if isinstance(loc, dict) and loc.get("lat") is not None and loc.get("lng") is not None:
        try:
            return (float(loc["lat"]), float(loc["lng"]))
        except (TypeError, ValueError):
            pass
    return routing.get_location_coord("대학 캠퍼스")


def _resolve_live_place_or_400(location_name: str) -> tuple[str, float, float]:
    """Resolve a place against NAVER Map or reject it before it can be shown."""
    matched = routing.resolve_naver_place(location_name, near=_place_bias_coord())
    if not matched:
        raise HTTPException(
            status_code=400,
            detail=(
                f"'{location_name}'은(는) 네이버 지도에서 확인되지 않아요. "
                "네이버 지도에 실제로 있는 장소를 검색해 선택해 주세요."
            ),
        )
    return str(matched["name"]), float(matched["lat"]), float(matched["lng"])


def _normalize_schedule_payload(
    payload: dict[str, Any],
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged = {**(existing or {}), **{k: v for k, v in payload.items() if v is not None}}
    title = str(merged.get("title") or "").strip()
    location_name = str(merged.get("location_name") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="일정 제목이 필요합니다.")
    if not location_name:
        raise HTTPException(status_code=400, detail="장소 이름이 필요합니다.")

    date_raw = str(merged.get("date") or "").strip()
    start_raw = str(merged.get("start_time") or "").strip()
    if not date_raw and "T" in start_raw:
        date_raw = start_raw[:10]
    if not date_raw:
        raise HTTPException(status_code=400, detail="날짜가 필요합니다.")
    try:
        date_value = datetime.fromisoformat(date_raw).date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"잘못된 날짜: {date_raw}") from exc
    date_str = date_value.strftime("%Y-%m-%d")

    if "T" in start_raw and start_raw[:10] != date_str:
        start_raw = f"{date_str}T{start_raw[11:]}"
    end_raw = str(merged.get("end_time") or "")
    if "T" in end_raw and end_raw[:10] != date_str:
        end_raw = f"{date_str}T{end_raw[11:]}"
    start_time = _coerce_local_datetime(date_str, start_raw)
    end_time = _coerce_local_datetime(date_str, end_raw)
    if datetime.fromisoformat(end_time) <= datetime.fromisoformat(start_time):
        raise HTTPException(status_code=400, detail="종료 시간은 시작 시간보다 늦어야 합니다.")

    lat = payload.get("lat")
    lng = payload.get("lng")
    location_changed = existing is None or location_name != str(existing.get("location_name") or "")
    if existing and not location_changed:
        if lat is None:
            lat = existing.get("lat")
        if lng is None:
            lng = existing.get("lng")
    if location_changed:
        lat = None
        lng = None
    if location_changed and routing.place_validation_active():
        location_name, resolved_lat, resolved_lng = _resolve_live_place_or_400(location_name)
        lat, lng = resolved_lat, resolved_lng
    elif lat is None or lng is None:
        coord = routing.resolve_coord(location_name)
        lat, lng = coord

    travel_plan = merged.get("travel_plan")
    if not isinstance(travel_plan, dict):
        travel_plan = {}
    return {
        "id": existing.get("id") if existing else None,
        "date": date_str,
        "title": title,
        "start_time": start_time,
        "end_time": end_time,
        "flexibility": merged.get("flexibility") or "HARD",
        "location_name": location_name,
        "lat": float(lat),
        "lng": float(lng),
        "status": merged.get("status") or "CONFIRMED",
        "related_room": str(merged.get("related_room") or ""),
        "travel_plan": travel_plan,
    }


def _next_block(day: str, at_iso: str) -> dict[str, Any] | None:
    blocks = [
        block
        for block in db.get_schedule(day)
        if block["flexibility"] != "TRAVEL" and block["status"] != "CANCELED"
    ]
    upcoming = [block for block in blocks if block["end_time"] >= at_iso]
    if upcoming:
        return upcoming[0]
    return blocks[-1] if blocks else None


def _active_transport() -> str:
    profile = db.get_active_profile() or {}
    return routing.normalize_mode(profile.get("preferred_transport"))


def _route_to(
    destination: str,
    mode: str | None = None,
    origin: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
) -> dict[str, Any]:
    resolved_mode = routing.normalize_mode(mode or _active_transport())
    origin_label = (origin or "").strip()

    if lat is None or lng is None:
        location = db.get_device_location()
        if location is not None and (
            origin_label in {"", "current", "현재 위치", "내 위치"}
            or origin_label == str(location.get("label") or "").strip()
        ):
            lat = float(location["lat"])
            lng = float(location["lng"])

    if lat is not None and lng is not None:
        return routing.calculate_route_from_coord(
            (float(lat), float(lng)), destination, mode=resolved_mode
        )

    if not origin_label or origin_label in {"current", "현재 위치"}:
        day = db.today_str()
        day_blocks = [
            block
            for block in db.get_schedule(day)
            if block["flexibility"] != "TRAVEL" and block["status"] != "CANCELED"
        ]
        destination_block = next(
            (block for block in day_blocks if block["location_name"] == destination),
            None,
        )
        if destination_block is not None:
            previous = [
                block
                for block in day_blocks
                if block["location_name"] != destination
                and block["end_time"] <= destination_block["start_time"]
            ]
        else:
            previous = [block for block in day_blocks if block["location_name"] != destination]
        if previous:
            origin_label = str(previous[-1].get("location_name") or "")
    if not origin_label or origin_label in {"current", "현재 위치"}:
        origin_label = "대학 캠퍼스"
    return routing.calculate_naver_route(origin_label, destination, mode=resolved_mode)


def _broadcast(reason: str, state: dict[str, Any] | None = None) -> None:
    events.publish(reason, state if state is not None else get_app_state())


def _emit_hook(
    event_type: str,
    payload: dict[str, Any] | None = None,
    source: str = "api",
    dedupe_key: str = "",
) -> dict[str, Any] | None:
    try:
        return hooks_store.enqueue_hook_event(
            event_type=event_type,
            payload=payload or {},
            source=source,
            dedupe_key=dedupe_key,
        )
    except Exception as exc:
        LOGGER.warning("hook enqueue failed (%s): %s", event_type, exc)
        return None


def _habit_preferences() -> dict[str, Any]:
    prefs = db.get_device_state("habit_preferences") or {}
    if not isinstance(prefs, dict):
        prefs = {}
    dismissed = prefs.get("dismissed")
    applied = prefs.get("applied")
    prefs["dismissed"] = dict(dismissed) if isinstance(dismissed, dict) else {}
    prefs["applied"] = dict(applied) if isinstance(applied, dict) else {}
    return prefs


def _save_habit_preferences(prefs: dict[str, Any]) -> None:
    db.set_device_state("habit_preferences", prefs)


def _habit_now() -> datetime:
    from datetime import timezone

    return datetime.now(timezone(timedelta(hours=9))).replace(tzinfo=None, microsecond=0)


def _current_habits(now: datetime | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    prefs = _habit_preferences()
    suppressed = set(prefs["dismissed"].keys()) | set(prefs["applied"].keys())
    result = habits.detect_habits(
        db.get_schedule(),
        now=now or _habit_now(),
        dismissed_ids=suppressed,
    )
    return result, prefs


def _habit_label(pattern: dict[str, Any]) -> str:
    kind = str(pattern.get("kind") or "weekly")
    if kind == "weekly":
        return f"매주 {pattern.get('weekday') or ''}요일"
    if kind == "biweekly":
        return f"격주 {pattern.get('weekday') or ''}요일"
    day = pattern.get("day_of_month") or ""
    return f"매월 {day}일"


def _create_habit_decision(
    pattern: dict[str, Any], *, approve: bool = False
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    upcoming = list(pattern.get("upcoming") or [])
    if not upcoming:
        return None, []
    before = db.get_schedule()
    location = str(pattern.get("location_name") or "장소 미정")
    lat, lng = routing.resolve_coord(location, allow_network=False)
    for block in before:
        if (
            habits.canonical_title(block.get("title")) == pattern.get("canonical_title")
            and block.get("location_name") == location
            and (float(block.get("lat") or 0.0) or float(block.get("lng") or 0.0))
        ):
            lat = float(block.get("lat") or 0.0)
            lng = float(block.get("lng") or 0.0)
            break
    created: list[dict[str, Any]] = []
    for occurrence in upcoming:
        created.append(
            {
                "id": f"blk_habit_{uuid.uuid4().hex[:10]}",
                "date": occurrence["date"],
                "title": str(pattern.get("title") or "반복 일정"),
                "start_time": occurrence["start_time"],
                "end_time": occurrence["end_time"],
                "flexibility": str(pattern.get("flexibility") or "SOFT"),
                "location_name": location,
                "lat": float(lat),
                "lng": float(lng),
                "status": "CONFIRMED",
                "related_room": "HABIT_ROUTINE",
                "travel_plan": {},
                "updated_at": db.now_iso(),
            }
        )
    after = sorted(before + created, key=scheduler._sort_key)
    label = _habit_label(pattern)
    title = str(pattern.get("title") or "반복 일정")
    start_hm = str(pattern.get("start_time") or "")
    diff_summary = (
        f"반복 습관 등록: {title} · {label} {start_hm} "
        f"({len(created)}회)"
    )
    reply_draft = (
        f"{title} 습관을 {label} {start_hm}에 반복 일정으로 잡아뒀어요. "
        "필요하면 되돌리거나 수정할 수 있어요."
    )
    decision_id = f"dec_{uuid.uuid4().hex[:10]}"
    record = db.save_decision(
        {
            "id": decision_id,
            "notification_id": "",
            "decision_type": "ACTION_PROPOSED",
            "confidence": float(pattern.get("confidence") or 0.8),
            "reason": (
                f"과거 {pattern.get('occurrences')}회 반복된 습관 패턴을 감지해 "
                f"앞으로 {len(created)}회 일정으로 등록합니다."
            ),
            "evidence": list(pattern.get("evidence") or []),
            "tool_calls": [],
            "route_info": None,
            "before_blocks": before,
            "after_blocks": after,
            "diff_summary": diff_summary,
            "reply_draft": reply_draft,
            "requires_approval": True,
            "approval_status": "PENDING",
            "reject_reason": "",
            "trace_file_path": "",
        }
    )
    if approve:
        approved = _approve_decision(decision_id)
        return approved, created
    return record, created


def _distance_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _process_hooks_now(approve_fn: Any | None = None) -> dict[str, Any]:
    result = automation.run_cycle(
        approve_fn=approve_fn if approve_fn is not None else _approve_decision
    )
    if result.get("changed"):
        _broadcast("automation", get_app_state())
    return result


def _run_automation_user_cycle(user_id: str | None) -> dict[str, Any]:
    token = db.set_current_user_id(user_id)
    try:
        tick_result = _run_background_tick_impl()
        hook_result = automation.run_cycle(approve_fn=_approve_decision)
        if hook_result.get("changed"):
            _broadcast("automation", get_app_state())
        return {
            "user_id": user_id or "default",
            "tick_alerts": len(tick_result.get("alerts") or []),
            "hooks": hook_result,
        }
    except Exception as exc:
        LOGGER.exception("automation cycle failed for user=%s", user_id or "default")
        hooks_store.update_automation_config(
            {"last_error": f"{type(exc).__name__}: {exc}"}
        )
        return {"user_id": user_id or "default", "error": str(exc)}
    finally:
        db.reset_current_user_id(token)


async def _automation_daemon() -> None:
    """Server-side 24/7 loop; a DB leader lease prevents duplicate cycles across processes."""
    await asyncio.sleep(2.0)
    owner = runtime.lease_owner()
    while True:
        try:
            await asyncio.to_thread(
                runtime.run_automation_iteration,
                _run_automation_user_cycle,
                owner=owner,
                ttl_seconds=settings.AUTOMATION_LEASE_TTL_SECONDS,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("automation daemon iteration failed")
        await asyncio.sleep(max(1.0, float(settings.AUTOMATION_INTERVAL_SECONDS)))


def _auto_plan_travel_for_days(days: set[str] | None = None) -> None:
    """Automatically design and persist bus/walk travel legs between events."""
    profile = db.get_active_profile() or {}
    preferred = str(profile.get("preferred_transport") or "TRANSIT")
    buffer_minutes = int(profile.get("buffer_minutes") or 10)
    current_all = db.get_schedule()
    if days is None:
        target_days = sorted({str(b.get("date") or "") for b in current_all if b.get("date")})
    else:
        target_days = sorted({str(d) for d in days if d})
    if not target_days:
        return

    for day in target_days:
        existing_day = [b for b in current_all if b.get("date") == day]
        planned = scheduler.auto_plan_day_travel(
            current_all,
            day=day,
            preferred_mode=preferred,
            buffer_minutes=buffer_minutes,
        )
        planned_auto = [
            b
            for b in planned
            if b.get("date") == day and scheduler._is_auto_travel(b)
        ]
        planned_ids = {b["id"] for b in planned_auto}
        existing_by_id = {b["id"]: b for b in existing_day}

        for block in existing_day:
            if scheduler._is_auto_travel(block) and block["id"] not in planned_ids:
                db.delete_schedule_block(block["id"])

        upserts: list[dict[str, Any]] = []
        for block in planned_auto:
            old = existing_by_id.get(block["id"])
            if old is None or any(
                old.get(field) != block.get(field)
                for field in (
                    "date",
                    "title",
                    "start_time",
                    "end_time",
                    "location_name",
                    "status",
                    "travel_plan",
                )
            ):
                upserts.append(block)
        if upserts:
            db.upsert_schedule_blocks(upserts)
        current_all = db.get_schedule()


def _ensure_initial_travel_plans() -> None:
    """Fill in automatic travel routes for seeded days that have none yet."""
    blocks = db.get_schedule()
    by_day: dict[str, list[dict[str, Any]]] = {}
    for b in blocks:
        if b.get("date"):
            by_day.setdefault(str(b["date"]), []).append(b)
    missing: set[str] = set()
    for day, day_blocks in by_day.items():
        events = sorted(
            [
                b
                for b in day_blocks
                if b.get("flexibility") != "TRAVEL" and b.get("status") != "CANCELED"
            ],
            key=lambda b: str(b.get("start_time") or ""),
        )
        if len(events) < 2:
            continue
        auto_travels = [b for b in day_blocks if scheduler._is_auto_travel(b)]
        if auto_travels:
            if settings.ROUTING_MODE != "mock" and any(
                str((b.get("travel_plan") or {}).get("source") or "") != "naver_transit"
                for b in auto_travels
            ):
                missing.add(day)
            continue
        if any(b.get("flexibility") == "TRAVEL" for b in day_blocks):
            continue
        has_move = any(
            not scheduler._same_location(prev.get("location_name"), nxt.get("location_name"))
            for prev, nxt in zip(events, events[1:])
        )
        if has_move:
            missing.add(day)
    if missing:
        _auto_plan_travel_for_days(missing)


def _sync_active_campus_from_persona(persona: dict[str, Any] | None = None) -> dict[str, Any] | None:
    p = persona if persona is not None else db.get_user_persona()
    school = str((p or {}).get("school") or "").strip()
    if not school:
        routing.set_active_campus(None, None)
        return None
    resolved = routing.resolve_campus_from_school(school)
    if resolved is not None:
        campus_name, coord = resolved
        routing.set_active_campus(campus_name, coord)
        return {"name": campus_name, "lat": coord[0], "lng": coord[1]}
    return None


def _apply_school_to_campus_blocks(school: str) -> None:
    resolved = routing.resolve_campus_from_school(school)
    if resolved is None:
        return
    campus_name, coord = resolved
    routing.set_active_campus(campus_name, coord)
    blocks = db.get_schedule()
    touched_days: set[str] = set()
    for blk in blocks:
        loc = str(blk.get("location_name") or "").strip()
        if loc == "대학 캠퍼스" or loc.startswith("대학 캠퍼스 "):
            suffix = loc[len("대학 캠퍼스"):]
            new_loc = f"{campus_name}{suffix}"
            db.update_schedule_block(
                blk["id"],
                {"location_name": new_loc, "lat": coord[0], "lng": coord[1]},
            )
            if blk.get("date"):
                touched_days.add(str(blk["date"]))
        elif blk.get("flexibility") == "TRAVEL" and "대학 캠퍼스" in str(blk.get("title") or ""):
            new_title = str(blk.get("title") or "").replace("대학 캠퍼스", campus_name)
            db.update_schedule_block(
                blk["id"],
                {
                    "title": new_title,
                    "location_name": str(blk.get("location_name") or "").replace("대학 캠퍼스", campus_name),
                },
            )
    if touched_days:
        _auto_plan_travel_for_days(touched_days)


def get_app_state() -> dict[str, Any]:
    now = datetime.now()
    persona = db.get_user_persona()
    campus_resolved = _sync_active_campus_from_persona(persona)
    if campus_resolved:
        persona = dict(persona)
        persona["campus_resolved"] = campus_resolved
    routines = db.evaluate_routines_and_completions()
    schedule_blocks = db.get_schedule()
    user_location = db.get_device_location()
    today_prefix = now.strftime("%Y-%m-%d")
    transit_guidance = routing.active_transit_guidance(
        [block for block in schedule_blocks if str(block.get("date") or "") == today_prefix],
        user_location,
        now,
    )
    return {
        "active_profile": db.get_active_profile(),
        "profiles": db.get_profiles(),
        "schedule_blocks": schedule_blocks,
        "notifications": db.get_notifications(limit=30),
        "decisions": db.get_decisions(limit=30),
        "action_history": db.get_action_history(limit=30),
        "chat_messages": db.get_chat_messages(limit=100),
        "phone_use_tasks": db.get_phone_use_tasks(limit=10),
        "today": today_prefix,
        "now": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "user_location": user_location,
        "transit_guidance": transit_guidance,
        "routing_mode": settings.routing_mode_label,
        "routing_config": settings.ROUTING_MODE,
        "has_ncp_key": settings.has_ncp_key,
        "ncp_client_id": settings.NCP_CLIENT_ID if settings.has_ncp_key else "",
        "deepseek_model": settings.DEEPSEEK_MODEL,
        "decision_model": settings.DECISION_MODEL,
        "decision_model_live": settings.decision_model_enabled,
        "decision_model_stats": decision_model.stats(),
        "langsmith_tracing": settings.LANGSMITH_TRACING,
        "installed_plugins": db.get_installed_plugins(),
        "toss_records": db.get_toss_records(limit=10),
        "call_transcripts": _attach_call_turns(db.get_call_transcripts(limit=10)),
        "screen_context": db.get_screen_context(),
        "weekly_routines": routines,
        "user_persona": persona,
        "onboarding": onboarding.public_status(persona),
        "user_memories": db.get_user_memories(limit=40),
        "voice_enrolled": (db.get_user_data_dir() / "voice_profile.json").exists(),
    }


def _ingest_single_notification(
    payload: dict[str, Any], *, auto_apply: bool | None = None
) -> dict[str, Any]:
    return notifications.process_notification(
        payload,
        auto_apply=auto_apply,
        approve_fn=_approve_decision,
    )


def _undo_store_path() -> Path:
    data_dir = db.get_user_data_dir()
    return data_dir / "undo_groups.json"


def _save_undo_snapshot(decision_id: str, before_blocks: list[dict[str, Any]]) -> None:
    p = _undo_store_path()
    store: dict[str, Any] = {}
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(loaded, dict):
                store = loaded
        except Exception:
            store = {}
    store[decision_id] = {"before_blocks": before_blocks, "saved_at": db.now_iso()}
    if len(store) > 30:
        keys = list(store.keys())[-30:]
        store = {k: store[k] for k in keys}
    p.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")


_DECISION_BLOCK_FIELDS = (
    "date",
    "title",
    "start_time",
    "end_time",
    "flexibility",
    "location_name",
    "lat",
    "lng",
    "status",
    "related_room",
    "travel_plan",
)


def _block_signature(block: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(block.get(field) for field in _DECISION_BLOCK_FIELDS)


def _complete_decision_block(block: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": block.get("id"),
        "date": block.get("date") or str(block.get("start_time") or "")[:10],
        "title": block.get("title") or "",
        "start_time": block.get("start_time"),
        "end_time": block.get("end_time"),
        "flexibility": block.get("flexibility") or "HARD",
        "location_name": block.get("location_name") or "",
        "lat": float(block.get("lat") or 0.0),
        "lng": float(block.get("lng") or 0.0),
        "status": block.get("status") or "CONFIRMED",
        "related_room": block.get("related_room") or "",
        "travel_plan": block.get("travel_plan") or {},
        "updated_at": block.get("updated_at") or db.now_iso(),
    }


def _apply_schedule_transition(
    source_blocks: list[dict[str, Any]],
    target_blocks: list[dict[str, Any]],
) -> None:
    """Apply only changed/added/removed blocks, preserving unrelated schedule edits."""
    source_map = {b["id"]: b for b in source_blocks if b.get("id")}
    target_map = {b["id"]: b for b in target_blocks if b.get("id")}

    for block_id, target in target_map.items():
        source = source_map.get(block_id)
        if source is None or _block_signature(source) != _block_signature(target):
            db.upsert_schedule_blocks([_complete_decision_block(target)])

    current_ids = {b["id"] for b in db.get_schedule()}
    for block_id in source_map:
        if block_id not in target_map and block_id in current_ids:
            db.delete_schedule_block(block_id)


def _approve_decision(decision_id: str, *, replan_travel: bool = True) -> dict[str, Any]:
    decision = db.get_decision(decision_id)
    if decision is None:
        raise HTTPException(status_code=404, detail="Decision not found")
    if decision["approval_status"] != "PENDING":
        raise HTTPException(status_code=400, detail="Decision is not pending")

    before_blocks = decision.get("before_blocks") or db.get_schedule()
    _save_undo_snapshot(decision_id, before_blocks)

    after_blocks = decision.get("after_blocks") or []
    if after_blocks:
        _apply_schedule_transition(before_blocks, after_blocks)

    affected_days = {
        str(b.get("date") or "")
        for b in list(before_blocks) + list(after_blocks)
        if b.get("date")
    }
    if affected_days and replan_travel:
        _auto_plan_travel_for_days(affected_days)

    updated = db.update_decision_status(decision_id, "APPROVED", reject_reason="")
    assert updated is not None
    tracer.update_trace_outcome(updated.get("trace_file_path", ""), "APPROVED", "")
    db.add_action_history(decision_id, "APPROVED", "")
    db.save_chat_message(
        role="system_event",
        content=f"일정 반영 확정 · {updated.get('diff_summary') or '시간표 업데이트 완료'}",
        attached_decision_id=decision_id,
    )
    return updated


def _reject_decision(decision_id: str, reason: str) -> dict[str, Any]:
    decision = db.get_decision(decision_id)
    if decision is None:
        raise HTTPException(status_code=404, detail="Decision not found")
    if decision["approval_status"] != "PENDING":
        raise HTTPException(status_code=400, detail="Decision is not pending")

    clean_reason = reason.strip() or "사용자 거절"
    updated = db.update_decision_status(
        decision_id,
        "REJECTED",
        reject_reason=clean_reason,
    )
    assert updated is not None
    tracer.update_trace_outcome(updated.get("trace_file_path", ""), "REJECTED", clean_reason)
    db.add_action_history(decision_id, "REJECTED", clean_reason)
    db.save_chat_message(
        role="assistant",
        content=f"제안을 거절하고 기존 시간표를 유지했습니다. 사유('{clean_reason}')를 기억해 다음 계산에 반영하겠습니다.",
        attached_decision_id=decision_id,
    )
    return updated


@app.middleware("http")
async def add_no_cache_for_ui(request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


# Keep CORS outermost so preflight and auth error responses receive CORS headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if settings.cors_allow_all else settings.cors_origins_list,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=not settings.cors_allow_all,
)


@app.get("/")
def serve_index() -> FileResponse:
    index_path = settings.FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend index.html not found")
    return FileResponse(str(index_path))


@app.get("/favicon.ico", include_in_schema=False)
def serve_favicon() -> FileResponse:
    icon = settings.FRONTEND_DIR / "favicon.svg"
    if not icon.exists():
        raise HTTPException(status_code=404, detail="Favicon not found")
    return FileResponse(str(icon), media_type="image/svg+xml")


@app.get("/api/health")
def api_health() -> dict[str, bool]:
    return {"ok": True}


@app.get("/api/health/ready")
def api_health_ready() -> dict[str, Any]:
    db.init_db()
    with db.get_conn() as conn:
        schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        quick = conn.execute("PRAGMA quick_check").fetchone()[0]
    return {
        "ok": True,
        "db_ready": str(quick) == "ok",
        "schema_version": schema_version,
        "version": APP_VERSION,
    }


def _file_fingerprint(path: Path) -> dict[str, Any]:
    try:
        stat = path.stat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
        return {"sha256_12": digest, "size": stat.st_size}
    except OSError:
        return {"sha256_12": "", "size": 0}


@app.get("/api/version")
def api_version() -> dict[str, Any]:
    return {
        "ok": True,
        "version": APP_VERSION,
        "started_at": _PROCESS_STARTED_AT,
        "git_commit": os.getenv("GIT_COMMIT", ""),
        "build_time": os.getenv("BUILD_TIME", ""),
        "files": {
            "backend/main.py": _file_fingerprint(settings.ROOT_DIR / "backend" / "main.py"),
            "frontend/app.js": _file_fingerprint(settings.FRONTEND_DIR / "app.js"),
            "frontend/styles.css": _file_fingerprint(settings.FRONTEND_DIR / "styles.css"),
            "frontend/index.html": _file_fingerprint(settings.FRONTEND_DIR / "index.html"),
        },
    }


@app.get("/api/diagnostics")
def api_diagnostics() -> dict[str, Any]:
    db.init_db()
    db_stats = db.get_db_stats()
    heartbeat = db.get_device_state("proactive_heartbeat") or {}
    capture_status = db.get_device_state("capture_status") or {}
    location = db.get_device_location() or {}
    config = hooks_store.get_automation_config()
    log_path = _app_log_file()
    trace_count = 0
    trace_bytes = 0
    try:
        for trace_path in settings.TRACES_DIR.glob("trace_*.json"):
            trace_count += 1
            try:
                trace_bytes += trace_path.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return {
        "ok": True,
        "version": APP_VERSION,
        "started_at": _PROCESS_STARTED_AT,
        "db": db_stats,
        "automation": {
            "enabled": bool(config.get("enabled", True)),
            "auto_apply": bool(config.get("auto_apply", True)),
            "last_cycle_at": config.get("last_cycle_at", ""),
            "last_success_at": config.get("last_success_at", ""),
            "last_error": config.get("last_error", ""),
        },
        "device": {
            "proactive_heartbeat": heartbeat,
            "capture_status": capture_status,
            "location": {
                "label": location.get("label", ""),
                "updated_at": location.get("updated_at", ""),
            },
        },
        "storage": {
            "app_logs_bytes": log_path.stat().st_size if log_path.exists() else 0,
            "trace_files": trace_count,
            "trace_bytes": trace_bytes,
        },
        "capabilities": {
            "deepseek_live": settings.has_deepseek_key,
            "decision_model_live": settings.decision_model_enabled,
            "decision_model": settings.DECISION_MODEL,
            "decision_model_health": decision_model.health(),
            "local_stt": bool(os.getenv("LOCAL_STT_URL", "http://127.0.0.1:9001/transcribe").strip()),
            "cloud_stt_fallback": any(
                bool(os.getenv(key, "").strip())
                for key in ("OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")
            ),
            "routing_mode": settings.routing_mode_label,
        },
    }


@app.get("/api/state")
def api_state() -> dict[str, Any]:
    db.init_db()
    return get_app_state()


@app.get("/api/events")
async def api_events(request: Request) -> StreamingResponse:
    db.init_db()
    uid = db.get_current_user_id()

    async def event_generator():
        ctx_tok = db.set_current_user_id(uid)
        try:
            initial_state = get_app_state()
        finally:
            db.reset_current_user_id(ctx_tok)
        yield events.encode_sse(
            "state", {"reason": "initial", "state": initial_state}
        )
        async for payload in events.subscribe(user_id=uid):
            if await request.is_disconnected():
                break
            if payload.get("__keepalive__"):
                yield ": keepalive\n\n"
                continue
            yield events.encode_sse("state", payload)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/reset")
def api_reset() -> dict[str, Any]:
    db.reset_db_empty()
    _ROUTE_CACHE.clear()
    _ROUTE_COMPARE_CACHE.clear()
    _BACKGROUND_TICK_CACHE.clear()
    _auto_plan_travel_for_days()
    state = get_app_state()
    _broadcast("reset", state)
    return state


@app.get("/api/places")
def api_places(q: str = Query(default="", max_length=120)) -> dict[str, Any]:
    db.init_db()
    return {"places": routing.search_places(q, near=_place_bias_coord())}


@app.post("/api/device/capture-status")
async def api_device_capture_status(request: Request) -> dict[str, Any]:
    """Record Android capture-service health so diagnostics can spot a missing listener permission."""
    db.init_db()
    body = await request.json()
    if not isinstance(body, dict):
        body = {}
    payload = {
        "notification_listener": bool(body.get("notification_listener")),
        "accessibility": bool(body.get("accessibility")),
        "background_location": bool(body.get("background_location")),
        "last_notification_at": str(body.get("last_notification_at") or "")[:60],
        "last_status": str(body.get("last_status") or "")[:300],
        "device": str(body.get("device") or "")[:120],
        "app_version": str(body.get("app_version") or "")[:40],
        "updated_at": db.now_iso(),
    }
    db.set_device_state("capture_status", payload)
    return {"ok": True, "capture_status": payload}


@app.get("/api/adherence")
def api_adherence() -> dict[str, Any]:
    db.init_db()
    items = adherence.evaluate_schedule_adherence(
        db.get_schedule(),
        db.get_device_location(),
        datetime.now().replace(microsecond=0),
        db.get_active_profile(),
    )
    return {"ok": True, "items": items, "generated_at": db.now_iso()}


@app.get("/api/habits")
def api_habits() -> dict[str, Any]:
    db.init_db()
    result, _prefs = _current_habits()
    return {"ok": True, **result}


@app.post("/api/habits/{pattern_id}/apply")
def api_habit_apply(pattern_id: str) -> dict[str, Any]:
    db.init_db()
    current, prefs = _current_habits()
    pattern = next(
        (item for item in current.get("patterns", []) if item.get("pattern_id") == pattern_id),
        None,
    )
    if pattern is None:
        raise HTTPException(status_code=404, detail="Habit pattern not found")
    decision, created = _create_habit_decision(pattern, approve=True)
    if decision is None or not created:
        return {
            "ok": True,
            "created_count": 0,
            "blocks": [],
            "decision_id": "",
            "habits": current,
            "state": get_app_state(),
            "message": "이미 반영할 새 반복 일정이 없어요.",
        }
    prefs["applied"][pattern_id] = db.now_iso()
    _save_habit_preferences(prefs)
    db.save_chat_message(
        role="assistant",
        content=(
            f"**{pattern.get('title')}** 습관을 {_habit_label(pattern)} "
            f"{pattern.get('start_time')}로 앞으로 {len(created)}회 일정에 잡아뒀어요. "
            "되돌리기로 취소할 수 있어요."
        ),
        attached_decision_id=decision.get("id") or None,
    )
    state = get_app_state()
    _broadcast("schedule", state)
    updated_habits, _ = _current_habits()
    return {
        "ok": True,
        "created_count": len(created),
        "blocks": created,
        "decision_id": decision.get("id") or "",
        "habits": updated_habits,
        "state": state,
    }


@app.post("/api/habits/{pattern_id}/dismiss")
def api_habit_dismiss(pattern_id: str) -> dict[str, Any]:
    db.init_db()
    prefs = _habit_preferences()
    prefs["dismissed"][pattern_id] = db.now_iso()
    _save_habit_preferences(prefs)
    current, _ = _current_habits()
    state = get_app_state()
    _broadcast("habit", state)
    return {"ok": True, "habits": current, "state": state}


_GENERIC_LOCATION_LABELS = {"", "현재 위치", "내 위치"}


@app.post("/api/location")
def api_location(req: DeviceLocationIn) -> dict[str, Any]:
    db.init_db()
    previous = db.get_device_location()
    previous_label = str((previous or {}).get("label") or "").strip()
    provided_label = (req.label or "").strip()
    now_iso = db.now_iso()

    def _coord(value: Any) -> float | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    anchor_lat: float | None = None
    anchor_lng: float | None = None
    anchor_at: str | None = None
    if previous is not None:
        stored_label_lat = _coord(previous.get("label_lat"))
        stored_label_lng = _coord(previous.get("label_lng"))
        if stored_label_lat is not None and stored_label_lng is not None:
            anchor_lat = stored_label_lat
            anchor_lng = stored_label_lng
            anchor_at = previous.get("label_at") or previous.get("updated_at")
        elif previous_label not in _GENERIC_LOCATION_LABELS:
            anchor_lat = _coord(previous.get("lat"))
            anchor_lng = _coord(previous.get("lng"))
            anchor_at = previous.get("updated_at")
            if anchor_lat is None or anchor_lng is None:
                anchor_lat = anchor_lng = anchor_at = None

    if anchor_lat is not None and anchor_lng is not None:
        dist_from_anchor = _distance_meters(anchor_lat, anchor_lng, req.lat, req.lng)
    else:
        dist_from_anchor = math.inf

    age_seconds = math.inf
    if anchor_at:
        try:
            parsed_at = datetime.fromisoformat(str(anchor_at).replace("Z", "+00:00"))
            now_dt = (
                datetime.now(parsed_at.tzinfo)
                if parsed_at.tzinfo is not None
                else datetime.now()
            )
            age_seconds = (now_dt - parsed_at).total_seconds()
        except (TypeError, ValueError):
            age_seconds = math.inf

    if provided_label not in _GENERIC_LOCATION_LABELS:
        clean_label = provided_label
        new_label_lat: float | None = req.lat
        new_label_lng: float | None = req.lng
        new_label_at: str | None = now_iso
    elif (
        previous is not None
        and anchor_lat is not None
        and anchor_lng is not None
        and previous_label not in _GENERIC_LOCATION_LABELS
        and dist_from_anchor < 150.0
        and age_seconds < 600.0
    ):
        clean_label = previous_label
        new_label_lat = anchor_lat
        new_label_lng = anchor_lng
        new_label_at = anchor_at
    else:
        clean_label = routing.reverse_geocode_naver(req.lat, req.lng)
        new_label_lat = req.lat
        new_label_lng = req.lng
        new_label_at = now_iso

    location = db.set_device_location(
        lat=req.lat,
        lng=req.lng,
        accuracy=req.accuracy,
        label=clean_label,
        label_lat=new_label_lat,
        label_lng=new_label_lng,
        label_at=new_label_at,
    )
    moved = (
        previous is None
        or (anchor_lat is not None and dist_from_anchor >= 150.0)
        or (clean_label != previous_label)
        or (
            provided_label not in _GENERIC_LOCATION_LABELS
            and previous_label != provided_label
        )
    )
    if moved:
        _emit_hook(
            "location.updated",
            payload={
                "lat": req.lat,
                "lng": req.lng,
                "accuracy": req.accuracy,
                "label": clean_label,
                "previous_label": (previous or {}).get("label") or "",
            },
            source="api.location",
            dedupe_key=(
                f"loc:{round(req.lat, 3)}:{round(req.lng, 3)}:"
                f"{datetime.now().strftime('%Y%m%d%H')}"
            ),
        )
    _broadcast("location")
    return {"user_location": location, "state": get_app_state(), "moved": moved}


_ROUTE_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_ROUTE_CACHE_TTL_SECONDS = 30.0
_ROUTE_CACHE_LOCK = threading.Lock()


@app.get("/api/route")
def api_route(
    destination: str = Query(default="", max_length=160),
    origin: str = Query(default="current", max_length=160),
    mode: str = Query(default="", max_length=20),
    lat: float | None = Query(default=None, ge=-90, le=90),
    lng: float | None = Query(default=None, ge=-180, le=180),
) -> dict[str, Any]:
    db.init_db()
    day = db.today_str()
    target = destination.strip()
    block = None
    if not target:
        block = _next_block(day, db.now_iso())
        if block is None:
            # The old 404 flooded logs whenever no appointment remained today.
            # Return a benign 200 and let clients render an empty route state.
            return {
                "route": None,
                "destination_block": None,
                "today": day,
                "reason": "no_upcoming",
            }
        target = str(block.get("location_name") or "")
    else:
        block = next(
            (b for b in db.get_schedule(day) if b["location_name"] == target), None
        )
    location = db.get_device_location() or {}
    cache_key = (
        db.get_current_user_id() or "",
        day,
        target,
        origin.strip(),
        mode.strip(),
        round(float(lat), 5) if lat is not None else None,
        round(float(lng), 5) if lng is not None else None,
        round(float(location.get("lat") or 0.0), 4),
        round(float(location.get("lng") or 0.0), 4),
        str(location.get("label") or ""),
    )
    now_monotonic = time.monotonic()
    with _ROUTE_CACHE_LOCK:
        cached = _ROUTE_CACHE.get(cache_key)
        if cached and now_monotonic - cached[0] < _ROUTE_CACHE_TTL_SECONDS:
            return cached[1]
    route = _route_to(target, mode=mode or None, origin=origin, lat=lat, lng=lng)
    payload = {"route": route, "destination_block": block, "today": day}
    with _ROUTE_CACHE_LOCK:
        if len(_ROUTE_CACHE) > 256:
            cutoff = now_monotonic - _ROUTE_CACHE_TTL_SECONDS
            for key in [k for k, (stamp, _) in _ROUTE_CACHE.items() if stamp < cutoff][:128]:
                _ROUTE_CACHE.pop(key, None)
        _ROUTE_CACHE[cache_key] = (now_monotonic, payload)
    return payload


_ROUTE_COMPARE_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_ROUTE_COMPARE_TTL_SECONDS = 15.0
_ROUTE_COMPARE_LOCK = threading.Lock()


@app.get("/api/route/compare")
def api_route_compare(
    destination: str = Query(default="", max_length=160),
    origin: str = Query(default="current", max_length=160),
    lat: float | None = Query(default=None, ge=-90, le=90),
    lng: float | None = Query(default=None, ge=-180, le=180),
) -> dict[str, Any]:
    db.init_db()
    day = db.today_str()
    target = destination.strip()
    if not target:
        block = _next_block(day, db.now_iso())
        target = str((block or {}).get("location_name") or "신부동 터미널")
    location = db.get_device_location() or {}
    cache_key = (
        db.get_current_user_id() or "",
        target,
        origin.strip(),
        round(float(lat), 5) if lat is not None else None,
        round(float(lng), 5) if lng is not None else None,
        round(float(location.get("lat") or 0.0), 4),
        round(float(location.get("lng") or 0.0), 4),
        str(location.get("label") or ""),
    )
    now_monotonic = time.monotonic()
    with _ROUTE_COMPARE_LOCK:
        cached = _ROUTE_COMPARE_CACHE.get(cache_key)
        if cached and now_monotonic - cached[0] < _ROUTE_COMPARE_TTL_SECONDS:
            return cached[1]
    # Naver driving and transit directions are independent network calls.
    # Run them concurrently while preserving the per-user ContextVar for DB access.
    ctx_taxi = contextvars.copy_context()
    ctx_transit = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=2) as pool:
        taxi_future = pool.submit(
            ctx_taxi.run, _route_to, target, "TAXI", origin, lat, lng
        )
        transit_future = pool.submit(
            ctx_transit.run, _route_to, target, "TRANSIT", origin, lat, lng
        )
        taxi_route = taxi_future.result()
        transit_route = transit_future.result()
    o_coord = taxi_route.get("origin_coord") or {}
    d_coord = taxi_route.get("dest_coord") or {}
    if o_coord.get("lat") is not None and d_coord.get("lat") is not None:
        walk_route = routing.calculate_walk_route(
            (float(o_coord["lat"]), float(o_coord["lng"])),
            (float(d_coord["lat"]), float(d_coord["lng"])),
            origin_label=str(taxi_route.get("origin") or origin),
            dest_label=str(taxi_route.get("destination") or target),
        )
    else:
        dist_km = float(taxi_route.get("distance_km") or 1.0)
        walk_mins = max(1, int(round(dist_km / 4.2 * 60.0)))
        walk_route = {
            **taxi_route,
            "mode": "WALK",
            "duration_minutes": walk_mins,
            "taxi_fare": 0,
        }
    payload = {
        "transit": transit_route,
        "taxi": taxi_route,
        "walk": walk_route,
    }
    with _ROUTE_COMPARE_LOCK:
        if len(_ROUTE_COMPARE_CACHE) >= 64:
            _ROUTE_COMPARE_CACHE.clear()
        _ROUTE_COMPARE_CACHE[cache_key] = (time.monotonic(), payload)
    return payload


@app.post("/api/schedule")
def api_create_schedule(req: ScheduleBlockCreate) -> dict[str, Any]:
    db.init_db()
    normalized = _normalize_schedule_payload(req.model_dump())
    block = db.create_schedule_block(normalized)
    _auto_plan_travel_for_days({block["date"]})
    _emit_hook(
        "schedule.changed",
        payload={"action": "create", "block_id": block["id"], "day": block["date"]},
        source="api.schedule.create",
        dedupe_key=f"schedule:create:{block['id']}:{db.now_iso()}",
    )
    db.save_chat_message(
        role="system_event",
        content=f"일정 추가 · {block['title']} ({block['start_time'][11:16]}, {block['location_name']})",
    )
    state = get_app_state()
    _broadcast("schedule_created", state)
    return {"block": block, "state": state}


@app.patch("/api/schedule/{block_id}")
def api_update_schedule(block_id: str, req: ScheduleBlockUpdate) -> dict[str, Any]:
    db.init_db()
    existing = db.get_schedule_block(block_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Schedule block not found")
    payload = req.model_dump(exclude_unset=True)
    normalized = _normalize_schedule_payload(payload, existing)
    block = db.update_schedule_block(block_id, normalized)
    if block is None:
        raise HTTPException(status_code=404, detail="Schedule block not found")
    if block.get("flexibility") != "TRAVEL":
        affected = {str(block.get("date") or "")}
        if existing.get("date"):
            affected.add(str(existing["date"]))
        affected.discard("")
        if affected:
            _auto_plan_travel_for_days(affected)
        _emit_hook(
            "schedule.changed",
            payload={
                "action": "update",
                "block_id": block["id"],
                "day": block.get("date") or "",
                "fields": sorted(payload.keys()),
            },
            source="api.schedule.update",
            dedupe_key=f"schedule:update:{block['id']}:{db.now_iso()}",
        )
    db.save_chat_message(
        role="system_event",
        content=f"일정 수정 · {block['title']} ({block['start_time'][11:16]}, {block['location_name']})",
    )
    state = get_app_state()
    _broadcast("schedule_updated", state)
    return {"block": block, "state": state}


@app.delete("/api/schedule/{block_id}")
def api_delete_schedule(block_id: str) -> dict[str, Any]:
    db.init_db()
    existing = db.get_schedule_block(block_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Schedule block not found")
    db.delete_schedule_block(block_id)
    if existing.get("date"):
        _auto_plan_travel_for_days({str(existing["date"])})
        _emit_hook(
            "schedule.changed",
            payload={
                "action": "delete",
                "block_id": block_id,
                "day": existing["date"],
            },
            source="api.schedule.delete",
            dedupe_key=f"schedule:delete:{block_id}:{db.now_iso()}",
        )
    db.save_chat_message(
        role="system_event",
        content=f"일정 삭제 · {existing['title']} ({existing['start_time'][11:16]})",
    )
    state = get_app_state()
    _broadcast("schedule_deleted", state)
    return {"deleted": block_id, "state": state}


@app.post("/api/profile/select")
def api_profile_select(req: ProfileSelectRequest) -> dict[str, Any]:
    try:
        active = db.select_profile(req.profile_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    db.save_chat_message(
        role="system_event",
        content=f"프로필 전환 · {active['name']} (버퍼 {active['buffer_minutes']}분)",
    )
    _broadcast("profile")
    return {"active_profile": active, "profiles": db.get_profiles()}


@app.get("/api/user/persona")
def api_get_user_persona() -> dict[str, Any]:
    return {"ok": True, "user_persona": db.get_user_persona()}


@app.post("/api/user/persona")
async def api_save_user_persona(request: Request) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="invalid payload")
    body["_allow_empty"] = True
    saved = db.save_user_persona(body)
    if saved.get("school"):
        _apply_school_to_campus_blocks(str(saved["school"]))
    _broadcast("profile")
    return {"ok": True, "user_persona": saved, "state": get_app_state()}


@app.get("/api/onboarding/status")
def api_onboarding_status() -> dict[str, Any]:
    db.init_db()
    persona = db.get_user_persona()
    return {
        "ok": True,
        "onboarding": onboarding.public_status(persona),
        "state": get_app_state(),
    }


@app.post("/api/onboarding/start")
def api_onboarding_start(req: OnboardingStartRequest | None = None) -> dict[str, Any]:
    db.init_db()
    force = bool(req.force) if req else False
    result = onboarding.start_prompt(force=force)
    state = get_app_state()
    if result.get("created"):
        events.publish("chat", state)
    return {
        "ok": True,
        "started": bool(result.get("started")),
        "done": bool(result.get("done")),
        "created": bool(result.get("created")),
        "next_field": str(result.get("next_field") or ""),
        "question": str(result.get("question_text") or ""),
        "options": result.get("options") or [],
        "input_type": str(result.get("input_type") or "text"),
        "message": result.get("message"),
        "onboarding": onboarding.public_status(),
        "state": state,
    }


@app.get("/api/memories")
def api_get_memories(q: str = "") -> dict[str, Any]:
    items = db.get_user_memories(limit=50, query=q)
    return {"ok": True, "memories": items}


@app.delete("/api/memories/{memory_id}")
def api_delete_memory(memory_id: str) -> dict[str, Any]:
    ok = db.delete_user_memory(memory_id)
    _broadcast("profile")
    return {"ok": ok, "state": get_app_state()}


@app.get("/api/chat-rooms")
def api_chat_rooms(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    db.init_db()
    return {"ok": True, "rooms": room_memory.list_rooms(limit=limit)}


@app.get("/api/chat-rooms/detail")
def api_chat_room_detail(
    room_title: str = Query(..., min_length=1, max_length=200),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    db.init_db()
    room = room_memory.get_room(room_title, limit=limit, sync_from_db=True)
    if room is None:
        raise HTTPException(status_code=404, detail="Chat room not found")
    return {"ok": True, **room}


@app.get("/api/chat-rooms/search")
def api_chat_rooms_search(
    room_title: str = Query(..., min_length=1, max_length=200),
    q: str = Query(default="", max_length=300),
    limit: int = Query(default=5, ge=1, le=20),
) -> dict[str, Any]:
    db.init_db()
    result = room_memory.search_room_memory(
        room_title,
        q,
        limit=limit,
        sync_from_db=True,
    )
    if not result.get("exists"):
        raise HTTPException(status_code=404, detail="Chat room not found")
    return {"ok": True, **result}


@app.put("/api/chat-rooms/relationship")
def api_chat_room_relationship(
    req: RoomRelationshipUpdate,
    room_title: str = Query(..., min_length=1, max_length=200),
) -> dict[str, Any]:
    db.init_db()
    try:
        updated = room_memory.set_relationship(
            room_title,
            relationship_type=req.relationship_type,
            tone=req.tone,
            label=req.label,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Chat room not found")
    return {"ok": True, "relationship": updated}


@app.get("/api/people")
def api_people(refresh: bool = False) -> dict[str, Any]:
    db.init_db()
    graph = people_graph.list_people(refresh=refresh)
    people = people_graph.human_people(graph.get("people"))
    return {
        "ok": True,
        "updated_at": graph.get("updated_at", ""),
        "people_count": len(people),
        "people": people,
    }


@app.get("/api/people/resolve")
def api_people_resolve(
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=5, ge=1, le=20),
) -> dict[str, Any]:
    db.init_db()
    result = people_graph.resolve_person(q, limit=limit)
    return {"ok": True, **result}


@app.post("/api/people/refresh")
def api_people_refresh() -> dict[str, Any]:
    db.init_db()
    graph = people_graph.build_graph()
    people = people_graph.human_people(graph.get("people"))
    return {
        "ok": True,
        "updated_at": graph.get("updated_at", ""),
        "people_count": len(people),
        "people": people,
    }


@app.get("/api/scenarios")
def api_scenarios() -> dict[str, Any]:
    return {"scenarios": _load_scenarios()}


@app.post("/api/notifications/ingest")
def api_notifications_ingest(req: NotificationIn) -> dict[str, Any]:
    db.init_db()
    decision = _ingest_single_notification(req.model_dump())
    state = get_app_state()
    if decision.get("decision_type") in ("ACTION_PROPOSED", "HOLD"):
        _broadcast("notification", state)
    return {"decision": decision, "state": state}


@app.post("/api/scenarios/{scenario_id}/run")
def api_run_scenario(scenario_id: str) -> dict[str, Any]:
    db.init_db()
    if not db.get_schedule():
        db.reset_db_from_seed()
        _ensure_initial_travel_plans()
    scenarios = _load_scenarios()
    scenario = next((s for s in scenarios if s["id"] == scenario_id), None)
    if scenario is None:
        raise HTTPException(status_code=404, detail=f"Unknown scenario: {scenario_id}")

    decisions: list[dict[str, Any]] = []
    if scenario_id == "scn_5_reject_and_personalize":
        steps = scenario.get("steps") or {}
        initial_profile = steps.get("initial_profile", "profile_a")
        switch_profile = steps.get("switch_profile", "profile_b")
        reject_reason = steps.get("reject_reason", "운동은 9시 고정으로 가고 싶어")

        db.select_profile(initial_profile)
        first_notif = scenario["notifications"][0]
        first_dec = _ingest_single_notification(first_notif, auto_apply=False)
        decisions.append(first_dec)

        if first_dec["approval_status"] == "PENDING":
            rejected_dec = _reject_decision(first_dec["id"], reject_reason)
            decisions[-1] = rejected_dec

        next_prof = db.select_profile(switch_profile)
        db.save_chat_message(
            role="system_event",
            content=f"프로필 전환 · {next_prof['name']} (버퍼 {next_prof['buffer_minutes']}분)",
        )
        replay_notif = steps.get("replay_notification") or first_notif
        second_dec = _ingest_single_notification(replay_notif, auto_apply=False)
        decisions.append(second_dec)
    else:
        for notif_payload in scenario.get("notifications", []):
            decisions.append(_ingest_single_notification(notif_payload, auto_apply=False))

    state = get_app_state()
    _broadcast("scenario", state)
    return {
        "decision": decisions[-1] if decisions else None,
        "decisions": decisions,
        "state": state,
    }


@app.post("/api/decisions/{decision_id}/approve")
def api_approve_decision(decision_id: str) -> dict[str, Any]:
    updated = _approve_decision(decision_id)
    day = str(updated.get("created_at") or "")[:10]
    blocks_after = updated.get("after_blocks") or []
    days = sorted({str(b.get("date") or "") for b in blocks_after if b.get("date")})
    _emit_hook(
        "schedule.changed",
        payload={"action": "approve", "decision_id": decision_id, "day": days[0] if days else day},
        source="api.decision.approve",
        dedupe_key=f"schedule:approve:{decision_id}",
    )
    state = get_app_state()
    _broadcast("approved", state)
    return {"decision": updated, "state": state}


@app.post("/api/decisions/{decision_id}/reject")
def api_reject_decision(decision_id: str, req: RejectDecisionRequest) -> dict[str, Any]:
    updated = _reject_decision(decision_id, req.reason)
    state = get_app_state()
    _broadcast("rejected", state)
    return {"decision": updated, "state": state}


@app.post("/api/decisions/{decision_id}/undo")
def api_undo_decision(decision_id: str) -> dict[str, Any]:
    decision = db.get_decision(decision_id)
    if decision is None:
        raise HTTPException(status_code=404, detail="Decision not found")
    p = _undo_store_path()
    before_blocks = decision.get("before_blocks") or []
    if p.exists():
        try:
            store = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(store, dict) and decision_id in store:
                before_blocks = store[decision_id].get("before_blocks") or before_blocks
        except Exception:
            pass
    after_blocks = decision.get("after_blocks") or []
    if after_blocks or before_blocks:
        _apply_schedule_transition(after_blocks, before_blocks)
        affected_days = {
            str(b.get("date") or "")
            for b in list(before_blocks) + list(after_blocks)
            if b.get("date")
        }
        if affected_days:
            _auto_plan_travel_for_days(affected_days)
    updated = db.update_decision_status(decision_id, "UNDONE", reject_reason="사용자 되돌리기")
    db.add_action_history(decision_id, "UNDONE", "사용자 되돌리기")
    days = sorted(
        {
            str(b.get("date") or "")
            for b in list(before_blocks) + list(after_blocks)
            if b.get("date")
        }
    )
    _emit_hook(
        "schedule.changed",
        payload={"action": "undo", "decision_id": decision_id, "day": days[0] if days else ""},
        source="api.decision.undo",
        dedupe_key=f"schedule:undo:{decision_id}:{db.now_iso()}",
    )
    db.save_chat_message(
        role="system_event",
        content=f"방금 반영을 되돌렸어요 · {decision.get('diff_summary') or '이전 시간표 복원'}",
        attached_decision_id=decision_id,
    )
    state = get_app_state()
    _broadcast("undone", state)
    return {"ok": True, "decision": updated, "state": state}


@app.post("/api/chat/stream")
async def api_chat_stream(req: ChatStreamRequest) -> StreamingResponse:
    db.init_db()

    async def event_generator():
        async for evt in stream_pi_chat(req.message):
            event_name = evt["event"]
            data = dict(evt["data"])
            if event_name == "done":
                data["state"] = get_app_state()
                events.publish("chat", data["state"])
            payload = json.dumps(data, ensure_ascii=False)
            yield f"event: {event_name}\ndata: {payload}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/phone/agent/health")
def api_phone_agent_health() -> dict[str, Any]:
    return phone_agent.health()


@app.post("/api/phone/use/tasks")
def api_phone_use_create(req: PhoneUseTaskCreate) -> dict[str, Any]:
    """Queue a phone-control goal so chat, hooks, plugins, or automations can share it."""
    db.init_db()
    try:
        task = phone_use.request_task(
            goal=req.goal,
            source=req.source,
            conversation_id=req.conversation_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "task": task}


@app.get("/api/phone/use/tasks/pending")
def api_phone_use_pending(limit: int = Query(default=5, ge=1, le=20)) -> dict[str, Any]:
    db.init_db()
    return {"ok": True, "tasks": phone_use.pending_tasks(limit=limit)}


@app.get("/api/phone/use/tasks/{task_id}")
def api_phone_use_task(task_id: str) -> dict[str, Any]:
    db.init_db()
    task = phone_use.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Phone use task not found")
    return {"ok": True, "task": task}


@app.post("/api/phone/use/tasks/{task_id}/start")
def api_phone_use_start(task_id: str, request: Request) -> dict[str, Any]:
    db.init_db()
    client_id = request.headers.get("X-Device-Id") or "android"
    task = phone_use.claim_task(task_id, client_id=client_id)
    if task is None:
        existing = phone_use.get_task(task_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Phone use task not found")
        raise HTTPException(status_code=409, detail=f"Phone use task is {existing.get('status')}")
    return {"ok": True, "task": task}


async def _finish_phone_use(req: PhoneUseResultRequest, task_id: str | None = None) -> dict[str, Any]:
    db.init_db()
    resolved_id = task_id or req.task_id
    try:
        outcome = await phone_use.complete_task(
            task_id=resolved_id,
            goal=req.goal,
            source=req.source,
            conversation_id=req.conversation_id,
            status=req.status,
            outcome=req.outcome,
            reply=req.reply,
            summary=req.summary,
            steps=req.steps,
            plan=req.plan,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state = get_app_state()
    events.publish("chat", state)
    return {
        "ok": True,
        "task": outcome["task"],
        "message": outcome.get("message"),
        "duplicate": bool(outcome.get("duplicate")),
        "state": state,
    }


@app.post("/api/phone/use/tasks/{task_id}/result")
async def api_phone_use_task_result(task_id: str, req: PhoneUseResultRequest) -> dict[str, Any]:
    return await _finish_phone_use(req, task_id=task_id)


@app.post("/api/phone/use/result")
async def api_phone_use_result(req: PhoneUseResultRequest) -> dict[str, Any]:
    return await _finish_phone_use(req)


@app.post("/api/phone/agent/step")
async def api_phone_agent_step(req: PhoneAgentStepRequest) -> dict[str, Any]:
    try:
        return await phone_agent.plan_step(req)
    except phone_agent.PhoneAgentError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error


@app.websocket("/ws/phone/agent")
async def ws_phone_agent(websocket: WebSocket) -> None:
    await websocket.accept()
    try:
        while True:
            raw_text = await websocket.receive_text()
            try:
                payload = json.loads(raw_text)
                if isinstance(payload, dict) and payload.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
                    continue
                req = PhoneAgentStepRequest.model_validate(payload)
                result = await phone_agent.plan_step(req)
                await websocket.send_json(result)
            except WebSocketDisconnect:
                return
            except phone_agent.PhoneAgentError as error:
                await websocket.send_json({"ok": False, "error": str(error), "status_code": error.status_code})
            except Exception as error:
                await websocket.send_json({"ok": False, "error": str(error), "status_code": 400})
    except WebSocketDisconnect:
        return


@app.get("/api/traces/{decision_id}")
def api_get_trace(decision_id: str) -> JSONResponse:
    decision = db.get_decision(decision_id)
    if decision is None:
        raise HTTPException(status_code=404, detail="Decision not found")

    trace_data = tracer.load_trace(decision.get("trace_file_path", ""))
    if trace_data is None:
        # Fallback search in traces/ by decision_id suffix
        candidates = sorted(settings.TRACES_DIR.glob(f"*_{decision_id}.json"))
        if candidates:
            trace_data = json.loads(Path(candidates[-1]).read_text(encoding="utf-8"))
    if trace_data is None:
        raise HTTPException(status_code=404, detail="Trace file not found")

    return JSONResponse(
        content=trace_data,
        headers={
            "Content-Disposition": f'inline; filename="trace_{decision_id}.json"'
        },
    )


def _extract_bearer_token(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


@app.post("/api/auth/register")
def api_auth_register(req: AuthRegisterRequest) -> dict[str, Any]:
    try:
        return db.create_user(req.username, req.password, req.display_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/auth/login")
def api_auth_login(req: AuthLoginRequest) -> dict[str, Any]:
    result = db.authenticate_user(req.username, req.password)
    if not result:
        raise HTTPException(status_code=401, detail="아이디 또는 비밀번호가 맞지 않습니다.")
    return result


@app.get("/api/auth/config")
def api_auth_config() -> dict[str, Any]:
    return {
        "google_client_id": settings.GOOGLE_CLIENT_ID,
        "google_enabled": bool(settings.GOOGLE_CLIENT_ID),
    }


@app.post("/api/auth/google")
async def api_auth_google(req: GoogleAuthRequest) -> dict[str, Any]:
    if not settings.GOOGLE_CLIENT_ID:
        raise HTTPException(
            status_code=503,
            detail="서버에 GOOGLE_CLIENT_ID가 설정되어 있지 않습니다.",
        )
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"id_token": req.credential},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Google 인증 서버 연결 오류: {exc}") from exc

    if resp.status_code != 200:
        raise HTTPException(status_code=401, detail="유효하지 않은 Google 로그인 토큰입니다.")

    info = resp.json()
    aud = str(info.get("aud") or "")
    if aud != settings.GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=401, detail="Google Client ID가 일치하지 않습니다.")
    if str(info.get("email_verified", "")).lower() != "true":
        raise HTTPException(status_code=401, detail="이메일 인증이 완료되지 않은 Google 계정입니다.")

    email = str(info.get("email") or "").strip()
    name = str(info.get("name") or email.split("@")[0]).strip()
    sub = str(info.get("sub") or "").strip()
    if not email or not sub:
        raise HTTPException(status_code=401, detail="Google 계정 정보를 가져오지 못했습니다.")

    return db.upsert_google_user(email=email, name=name, sub=sub)


def _google_redirect_uri(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}/api/auth/google/callback"


@app.get("/api/auth/google/start")
def api_auth_google_start(request: Request) -> RedirectResponse:
    if not settings.GOOGLE_CLIENT_ID:
        return RedirectResponse(url="/?auth_error=missing_google_client_id")
    from urllib.parse import urlencode

    params = urlencode(
        {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "redirect_uri": _google_redirect_uri(request),
            "response_type": "code",
            "scope": "openid email profile",
            "access_type": "online",
            "prompt": "select_account",
        }
    )
    return RedirectResponse(url=f"https://accounts.google.com/o/oauth2/v2/auth?{params}")


@app.get("/api/auth/google/callback")
async def api_auth_google_callback(
    request: Request,
    code: str = "",
    error: str = "",
) -> RedirectResponse:
    from urllib.parse import quote

    if error or not code:
        msg = quote(error or "Google 로그인이 취소되었습니다.")
        return RedirectResponse(url=f"/?auth_error={msg}")
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        return RedirectResponse(url=f"/?auth_error={quote('서버에 Google OAuth 설정이 누락되었습니다.')}")

    redirect_uri = _google_redirect_uri(request)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            token_resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": settings.GOOGLE_CLIENT_ID,
                    "client_secret": settings.GOOGLE_CLIENT_SECRET,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            if token_resp.status_code != 200:
                return RedirectResponse(url=f"/?auth_error={quote('Google 토큰 교환에 실패했습니다.')}")
            id_token = token_resp.json().get("id_token", "")
            info_resp = await client.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"id_token": id_token},
            )
            if info_resp.status_code != 200:
                return RedirectResponse(url=f"/?auth_error={quote('Google 계정 확인에 실패했습니다.')}")
            info = info_resp.json()
    except httpx.HTTPError:
        return RedirectResponse(url=f"/?auth_error={quote('Google 인증 서버 연결 오류')}")

    if str(info.get("aud") or "") != settings.GOOGLE_CLIENT_ID:
        return RedirectResponse(url=f"/?auth_error={quote('Google Client ID가 일치하지 않습니다.')}")

    email = str(info.get("email") or "").strip()
    name = str(info.get("name") or email.split("@")[0]).strip()
    sub = str(info.get("sub") or "").strip()
    if not email or not sub:
        return RedirectResponse(url=f"/?auth_error={quote('Google 계정 정보를 가져오지 못했습니다.')}")

    session = db.upsert_google_user(email=email, name=name, sub=sub)
    return RedirectResponse(url=f"/?google_token={quote(session['token'])}")


@app.get("/api/auth/me")
def api_auth_me(request: Request) -> dict[str, Any]:
    token = _extract_bearer_token(request)
    user = db.get_user_by_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    return {"user": user}


@app.post("/api/auth/logout")
def api_auth_logout(request: Request) -> dict[str, Any]:
    token = _extract_bearer_token(request)
    if token:
        db.delete_session(token)
    return {"ok": True}


@app.patch("/api/settings")
def api_update_settings(req: UserSettingsUpdate, request: Request) -> dict[str, Any]:
    token = _extract_bearer_token(request)
    user = db.get_user_by_token(token) if token else None
    patch = req.model_dump(exclude_none=True)

    if req.preferred_transport is not None:
        profiles = db.get_profiles()
        target_id = next(
            (p["profile_id"] for p in profiles if p["preferred_transport"] == req.preferred_transport),
            None,
        )
        if target_id:
            db.select_profile(target_id)
            events.publish("profile", get_app_state())

    updated_user = None
    if user:
        updated_user = db.update_user_settings(user["id"], patch)

    return {
        "ok": True,
        "user": updated_user,
        "state": get_app_state(),
    }


def _week_day_date_map() -> dict[int, str]:
    from datetime import date as _date, timedelta as _td

    today_dt = _date.fromisoformat(db.today_str())
    mapping: dict[int, str] = {}
    for offset in range(7):
        d = today_dt + _td(days=offset)
        mapping[d.weekday()] = d.isoformat()
    return mapping


def _parse_weekday_index(day_val: Any) -> int | None:
    s = str(day_val or "").strip().lower()
    if not s:
        return None
    table = {
        "월": 0, "월요일": 0, "mon": 0, "monday": 0,
        "화": 1, "화요일": 1, "tue": 1, "tuesday": 1,
        "수": 2, "수요일": 2, "wed": 2, "wednesday": 2,
        "목": 3, "목요일": 3, "thu": 3, "thursday": 3,
        "금": 4, "금요일": 4, "fri": 4, "friday": 4,
        "토": 5, "토요일": 5, "sat": 5, "saturday": 5,
        "일": 6, "일요일": 6, "sun": 6, "sunday": 6,
    }
    for k, idx in table.items():
        if k in s:
            return idx
    return None


def _record_saved_file(name: str, kind: str, preview: str) -> None:
    import json as _json

    data_dir = db.get_user_data_dir()
    idx_path = data_dir / "files_index.json"
    items: list[dict[str, Any]] = []
    if idx_path.exists():
        try:
            loaded = _json.loads(idx_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(loaded, list):
                items = loaded
        except Exception:
            items = []
    items.append({
        "name": name,
        "kind": kind,
        "preview": preview[:180],
        "updated_at": db.now_iso(),
    })
    idx_path.write_text(_json.dumps(items[-100:], ensure_ascii=False, indent=2), encoding="utf-8")


def _sync_campus_timetable() -> list[dict[str, Any]]:
    week_map = _week_day_date_map()
    weekly_templates = [
        (0, "전공 설계 수업 (공학관 302호)", "13:00", "14:50", "대학 캠퍼스 공학관", 36.8358, 127.1476),
        (0, "팀 프로젝트 세미나 (학생회관)", "15:10", "16:30", "대학 캠퍼스 학생회관", 36.8371, 127.1502),
        (1, "자료구조 및 알고리즘 (공학관 204호)", "10:30", "12:00", "대학 캠퍼스 공학관", 36.8358, 127.1476),
        (1, "UX 디자인 스튜디오 (조형관 105호)", "14:00", "15:50", "대학 캠퍼스 조형관", 36.8364, 127.1489),
        (2, "전공 설계 수업 (공학관 302호)", "13:00", "14:50", "대학 캠퍼스 공학관", 36.8358, 127.1476),
        (2, "컴퓨터 네트워크 (공학관 401호)", "16:00", "17:30", "대학 캠퍼스 공학관", 36.8358, 127.1476),
        (3, "자료구조 및 알고리즘 (공학관 204호)", "10:30", "12:00", "대학 캠퍼스 공학관", 36.8358, 127.1476),
        (3, "데이터베이스 실무 (정보관 201호)", "14:00", "15:30", "대학 캠퍼스 정보관", 36.8362, 127.1481),
        (4, "캡스톤 디자인 랩 (공학관 305호)", "11:00", "12:50", "대학 캠퍼스 공학관", 36.8358, 127.1476),
    ]
    created: list[dict[str, Any]] = []
    for wd, title, st, et, loc, lat, lng in weekly_templates:
        target_date = week_map.get(wd)
        if not target_date:
            continue
        existing = [b for b in db.get_schedule(date=target_date) if b.get("related_room") == "CAMPUS_PLUGIN"]
        if any(b.get("title") == title and b.get("start_time", "").endswith(st) for b in existing):
            continue
        created.append(
            db.create_schedule_block(
                {
                    "date": target_date,
                    "title": title,
                    "start_time": st,
                    "end_time": et,
                    "flexibility": "HARD",
                    "location_name": loc,
                    "lat": lat,
                    "lng": lng,
                    "status": "CONFIRMED",
                    "related_room": "CAMPUS_PLUGIN",
                }
            )
        )
    if not created:
        return [b for b in db.get_schedule(date=db.today_str()) if b.get("related_room") == "CAMPUS_PLUGIN"]
    return created


@app.get("/api/plugins")
def api_get_plugins() -> dict[str, Any]:
    return {
        "installed_plugins": db.get_installed_plugins(),
        "toss_records": db.get_toss_records(limit=10),
        "call_transcripts": _attach_call_turns(db.get_call_transcripts(limit=10)),
        "screen_context": db.get_screen_context(),
        "weekly_routines": routines,
        "user_persona": persona,
        "onboarding": onboarding.public_status(persona),
        "user_memories": db.get_user_memories(limit=40),
        "voice_enrolled": (db.get_user_data_dir() / "voice_profile.json").exists(),
    }


@app.post("/api/plugins/toggle")
async def api_toggle_plugin(request: Request) -> dict[str, Any]:
    body = await request.json()
    plugin_id = str(body.get("plugin_id") or "").strip()
    enabled = bool(body.get("enabled", True))
    if not plugin_id:
        raise HTTPException(status_code=400, detail="plugin_id가 필요합니다.")

    installed = db.set_plugin_installed(plugin_id, enabled)
    if plugin_id == "campus-timetable" and not enabled:
        for blk in db.get_schedule():
            if blk.get("related_room") == "CAMPUS_PLUGIN":
                db.delete_schedule_block(blk["id"])

    state = get_app_state()
    events.publish("plugins", state)
    return {"ok": True, "installed_plugins": installed, "state": state}


@app.post("/api/plugins/campus/sync")
def api_campus_sync() -> dict[str, Any]:
    state = get_app_state()
    return {"ok": False, "error": "에브리타임 시간표 사진을 올려야 등록할 수 있어요.", "state": state}


@app.post("/api/plugins/campus/screenshot")
async def api_campus_screenshot(request: Request) -> dict[str, Any]:
    import base64
    import json as _json
    import re as _re
    import uuid

    form = await request.form()
    upload = form.get("file")
    caption = str(form.get("caption") or "").strip()
    filename = getattr(upload, "filename", "everytime.png") if upload else "everytime.png"
    raw_bytes = await upload.read() if upload and hasattr(upload, "read") else b""
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="에브리타임 시간표 사진을 올려주세요.")
    if raw_bytes:
        calls_dir = db.get_user_data_dir() / "calls"
        calls_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(filename).name
        (calls_dir / safe_name).write_bytes(raw_bytes)

    db.set_plugin_installed("campus-timetable", True)
    today = db.today_str()
    parsed_classes: list[dict[str, Any]] = []

    # 1. Try Vision LLM extraction on uploaded Everytime screenshot (Gemini / OpenAI / DeepSeek Vision)
    if raw_bytes and len(raw_bytes) <= 12 * 1024 * 1024:
        import os as _os
        import io as _io
        # Detect real image MIME from magic bytes (Android WebView often sends application/octet-stream)
        raw_mime = str(getattr(upload, "content_type", "") or "").lower()
        if raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
            mime = "image/png"
        elif raw_bytes[:2] == b"\xff\xd8":
            mime = "image/jpeg"
        elif raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
            mime = "image/webp"
        elif raw_mime.startswith("image/") and "*" not in raw_mime:
            mime = raw_mime
        else:
            mime = "image/jpeg" if filename.lower().endswith((".jpg", ".jpeg")) else "image/png"
        try:
            from PIL import Image as _PILImage
            im = _PILImage.open(_io.BytesIO(raw_bytes))
            if max(im.size) > 1080:
                im.thumbnail((1080, 1080))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            buf = _io.BytesIO()
            im.save(buf, format="JPEG", quality=82, optimize=True)
            resized = buf.getvalue()
            if resized:
                raw_bytes = resized
                mime = "image/jpeg"
        except Exception:
            pass
        b64 = base64.b64encode(raw_bytes).decode("ascii")

        vision_prompt = (
            "이 에브리타임(Everytime) 시간표 스크린샷에서 월~일 일주일 전체 수업을 빠짐없이 JSON 배열로만 추출해줘. "
            '형식: [{"day":"월","title":"과목명 (강의실)","start_time":"HH:MM","end_time":"HH:MM","location_name":"강의실/건물명"}]. '
            "day는 반드시 월, 화, 수, 목, 금, 토, 일 중 하나여야 해. 설명 없이 JSON 배열만 반환해."
        )
        gem_key = (_os.getenv("GEMINI_API_KEY") or _os.getenv("GOOGLE_API_KEY") or "").strip()
        if gem_key and not parsed_classes:
            try:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    vresp = await client.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gem_key}",
                        json={"contents": [{"parts": [{"text": vision_prompt}, {"inline_data": {"mime_type": mime, "data": b64}}]}]},
                    )
                    if vresp.status_code == 200:
                        cands = vresp.json().get("candidates") or []
                        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                        txt = "".join(str(p.get("text") or "") for p in parts)
                        m = _re.search(r"\[[\s\S]*\]", txt)
                        if m:
                            cand = _json.loads(m.group(0))
                            if isinstance(cand, list):
                                for item in cand[:40]:
                                    if isinstance(item, dict) and item.get("title") and item.get("start_time"):
                                        parsed_classes.append(item)
            except Exception:
                pass
        oai_key = _os.getenv("OPENAI_API_KEY", "").strip()
        if oai_key and not parsed_classes:
            try:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    vresp = await client.post(
                        "https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": f"Bearer {oai_key}"},
                        json={
                            "model": "gpt-4o-mini",
                            "messages": [{"role": "user", "content": [{"type": "text", "text": vision_prompt}, {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]}],
                            "temperature": 0.1,
                        },
                    )
                    if vresp.status_code == 200:
                        txt = str(((vresp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                        m = _re.search(r"\[[\s\S]*\]", txt)
                        if m:
                            cand = _json.loads(m.group(0))
                            if isinstance(cand, list):
                                for item in cand[:40]:
                                    if isinstance(item, dict) and item.get("title") and item.get("start_time"):
                                        parsed_classes.append(item)
            except Exception:
                pass
        if not parsed_classes:
            try:
                from langchain_core.messages import HumanMessage
                from backend.agent.llm import get_llm, is_live_llm_configured

                if is_live_llm_configured():
                    from langchain_openai import ChatOpenAI
                    llm = ChatOpenAI(
                        api_key=settings.DEEPSEEK_API_KEY,
                        base_url=settings.DEEPSEEK_BASE_URL,
                        model=settings.DEEPSEEK_MODEL,
                        temperature=0.1,
                        timeout=65.0,
                        max_retries=1,
                    )
                    msg = HumanMessage(
                        content=[
                            {"type": "text", "text": vision_prompt},
                            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                        ]
                    )
                    resp = llm.invoke([msg])
                    txt = str(getattr(resp, "content", "") or "")
                    m = _re.search(r"\[[\s\S]*\]", txt)
                    if m:
                        cand = _json.loads(m.group(0))
                        if isinstance(cand, list):
                            for item in cand[:40]:
                                if isinstance(item, dict) and item.get("title") and item.get("start_time"):
                                    parsed_classes.append(item)
                    _record_saved_file(filename, "에타 Vision 로그", f"mime={mime} size={len(raw_bytes)} parsed={len(parsed_classes)} txt={txt[:120]}")
            except Exception as _v_err:
                _record_saved_file(filename, "에타 Vision 오류", f"mime={mime} size={len(raw_bytes)} err={type(_v_err).__name__}: {_v_err}")

    # 2. Fallback: extract from caption if user typed class/time, else clean campus default
    if not parsed_classes and caption:
        tm = _re.search(r"(\d{1,2}:\d{2})\s*[~\-–]\s*(\d{1,2}:\d{2})", caption)
        if tm:
            parsed_classes.append(
                {
                    "title": _re.sub(r"\d{1,2}:\d{2}\s*[~\-–]\s*\d{1,2}:\d{2}", "", caption).strip() or "캠퍼스 수업",
                    "start_time": tm.group(1).zfill(5),
                    "end_time": tm.group(2).zfill(5),
                    "location_name": "대학 캠퍼스",
                }
            )

    week_map = _week_day_date_map()
    all_existing = db.get_schedule()
    non_campus = [b for b in all_existing if b.get("related_room") != "CAMPUS_PLUGIN"]
    proposed_campus: list[dict[str, Any]] = []

    if not parsed_classes:
        fail_msg = f"올려주신 사진(`{filename}`)에서 시간표를 읽지 못했어요. 요일(월~금)과 과목명·시간이 선명하게 보이도록 다시 캡처해서 올려주세요!"
        db.save_chat_message(role="assistant", content=fail_msg)
        state = get_app_state()
        events.publish("chat", state)
        return {"ok": False, "error": "사진에서 시간표를 인식하지 못했어요.", "state": state}

    for cls in parsed_classes:
        loc_name = str(cls.get("location_name") or "대학 캠퍼스")
        lat, lng = routing.resolve_coord(loc_name)
        wd_idx = _parse_weekday_index(cls.get("day"))
        target_date = week_map.get(wd_idx, today) if wd_idx is not None else today
        st_raw = str(cls.get("start_time") or "13:00")
        et_raw = str(cls.get("end_time") or "14:30")
        st_iso = st_raw if "T" in st_raw else f"{target_date}T{st_raw.zfill(5)}:00"
        et_iso = et_raw if "T" in et_raw else f"{target_date}T{et_raw.zfill(5)}:00"
        proposed_campus.append(
            {
                "id": f"blk_camp_{uuid.uuid4().hex[:8]}",
                "date": target_date,
                "title": str(cls.get("title") or "캠퍼스 수업"),
                "start_time": st_iso,
                "end_time": et_iso,
                "flexibility": "HARD",
                "location_name": loc_name,
                "lat": float(lat),
                "lng": float(lng),
                "status": "CONFIRMED",
                "related_room": "CAMPUS_PLUGIN",
            }
        )

    after_blocks = non_campus + proposed_campus
    decision_id = f"dec_{uuid.uuid4().hex[:10]}"
    db.save_decision(
        {
            "id": decision_id,
            "notification_id": "",
            "decision_type": "ACTION_PROPOSED",
            "confidence": 0.96,
            "reason": f"에브리타임 시간표({filename}) 주간 수업 {len(proposed_campus)}건 반영 제안",
            "evidence": [f"업로드 파일: {filename}", f"추출 수업 수: {len(proposed_campus)}건 (일주일)"],
            "diff_summary": f"에타 주간 시간표 {len(proposed_campus)}건 반영 제안",
            "reply_draft": "",
            "requires_approval": True,
            "approval_status": "PENDING",
            "reject_reason": "",
            "before_blocks": all_existing,
            "after_blocks": after_blocks,
            "route_info": None,
            "trace_file_path": "",
        }
    )

    _record_saved_file(filename, "에타 시간표", f"주간 수업 {len(proposed_campus)}건 반영 제안: " + ", ".join(b["title"] for b in proposed_campus[:4]))
    db.save_chat_message(
        role="assistant",
        content=(
            f"에타 시간표(`{filename}`)에서 **일주일 전체 수업 {len(proposed_campus)}건**을 읽었어요!\n"
            "아래 카드에서 **시간표 반영**을 누르면 7일치 변경 전/후 시간표를 날짜별로 비교한 뒤 확정할 수 있어요."
        ),
        attached_decision_id=decision_id,
    )
    state = get_app_state()
    events.publish("schedule", state)
    return {"ok": True, "synced_count": len(proposed_campus), "decision_id": decision_id, "filename": filename, "state": state}


@app.post("/api/plugins/toss/analyze")
async def api_toss_analyze(request: Request) -> dict[str, Any]:
    body = await request.json()
    raw_text = str(body.get("text") or "").strip()
    if not raw_text:
        raise HTTPException(status_code=400, detail="분석할 토스 알림 문구가 필요합니다.")
    parsed = _parse_toss_notification(raw_text, sender="토스", room_title="토스")
    if not parsed:
        parsed = {
            "merchant": raw_text[:20],
            "amount": 0,
            "tx_type": "알림",
            "place_hint": "",
            "raw_text": raw_text,
        }
    saved = db.save_toss_record(parsed)
    state = get_app_state()
    events.publish("plugins", state)
    return {"ok": True, "record": saved, "state": state}


@app.get("/api/context/screen")
def api_get_screen_context() -> dict[str, Any]:
    return {"screen_context": db.get_screen_context()}


@app.post("/api/context/screen")
async def api_set_screen_context(request: Request) -> dict[str, Any]:
    body = await request.json()
    text = str(body.get("text") or "").strip()
    source_app = str(body.get("source_app") or "screen").strip()
    ctx = db.set_screen_context(text=text, source_app=source_app)
    return {"ok": True, "screen_context": ctx}


@app.post("/api/schedule/{block_id}/toggle_complete")
def api_toggle_block_complete(block_id: str) -> dict[str, Any]:
    blk = db.get_schedule_block(block_id)
    if not blk:
        raise HTTPException(status_code=404, detail="Schedule block not found")
    next_status = "CONFIRMED" if blk.get("status") == "COMPLETED" else "COMPLETED"
    updated = db.update_schedule_block(block_id, {"status": next_status})
    state = get_app_state()
    events.publish("schedule", state)
    return {"ok": True, "block": updated, "state": state}


_background_tick_lock = threading.Lock()
_BACKGROUND_TICK_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_BACKGROUND_TICK_COALESCE_SECONDS = float(
    os.getenv("BACKGROUND_TICK_COALESCE_SECONDS", "5")
)


def _maybe_run_maintenance() -> None:
    """Run hourly retention/slimming so silent-decision growth stays bounded."""
    last_raw = db.get_device_state("last_maintenance_at")
    now = datetime.now()
    if isinstance(last_raw, str) and last_raw:
        try:
            elapsed = (now - datetime.fromisoformat(last_raw.replace("Z", "")[:19])).total_seconds()
            if 0 <= elapsed < 3600:
                return
        except ValueError:
            pass
    try:
        db.run_maintenance()
        db.set_device_state("last_maintenance_at", now.strftime("%Y-%m-%dT%H:%M:%S"))
    except Exception:
        LOGGER.exception("background maintenance failed")


def _run_background_tick_impl(force: bool = False) -> dict[str, Any]:
    key = db.get_current_user_id() or "default"
    with _background_tick_lock:
        now_monotonic = time.monotonic()
        if not force and _BACKGROUND_TICK_COALESCE_SECONDS > 0:
            cached = _BACKGROUND_TICK_CACHE.get(key)
            if cached and now_monotonic - cached[0] < _BACKGROUND_TICK_COALESCE_SECONDS:
                return {**cached[1], "coalesced": True}
        _maybe_run_maintenance()
        result = _run_background_tick_body()
        _BACKGROUND_TICK_CACHE[key] = (time.monotonic(), result)
        if len(_BACKGROUND_TICK_CACHE) > 256:
            cutoff = time.monotonic() - max(1.0, _BACKGROUND_TICK_COALESCE_SECONDS)
            for cache_key in [
                k for k, (stamp, _) in _BACKGROUND_TICK_CACHE.items() if stamp < cutoff
            ][:128]:
                _BACKGROUND_TICK_CACHE.pop(cache_key, None)
        return result


@app.post("/api/background/tick")
def api_background_tick(force: bool = Query(default=False)) -> dict[str, Any]:
    return _run_background_tick_impl(force=force)


def _run_background_tick_body() -> dict[str, Any]:
    """Background worker tick: process notifications, departure nudges, and daily morning briefing."""
    from datetime import datetime, timedelta, timezone

    unprocessed = [n for n in db.get_notifications(limit=20) if not n.get("processed")]
    try:
        external_signals.refresh_external_signals()
    except Exception:
        LOGGER.exception("external signal refresh failed")
    alerts: list[dict[str, Any]] = notifications.process_unprocessed_notifications(
        _approve_decision
    )

    # Departure nudge & daily morning briefing (once per event/day)
    data_dir = db.get_user_data_dir()
    bf_path = data_dir / "briefing_state.json"
    bf_state: dict[str, Any] = {}
    if bf_path.exists():
        try:
            bf_state = json.loads(bf_path.read_text(encoding="utf-8", errors="ignore"))
            if not isinstance(bf_state, dict):
                bf_state = {}
        except Exception:
            bf_state = {}

    now_kst = datetime.now(timezone(timedelta(hours=9)))
    today_str = now_kst.strftime("%Y-%m-%d")
    today_all = db.get_schedule(date=today_str)
    today_non_travel = [b for b in today_all if b.get("flexibility") != "TRAVEL"]
    today_non_travel.sort(key=lambda x: str(x.get("start_time") or ""))
    today_blocks = [b for b in today_non_travel if b.get("status") != "COMPLETED"]

    loc = db.get_device_location()
    origin_lbl = (loc.get("label") if loc else None) or "현재 위치"
    changed_bf = False
    transit_notified = False

    # 0. Location-aware bus boarding guidance for the active travel block.
    for travel_blk in today_all:
        if travel_blk.get("flexibility") != "TRAVEL":
            continue
        guidance = routing.build_transit_guidance(travel_blk, loc, now_kst)
        if not guidance:
            continue
        phase = str(guidance.get("status") or "GO_NOW")
        board_hm = str(guidance.get("boarding_at") or "")[11:16]
        guidance_key = f"transit:{today_str}:{travel_blk.get('id')}:{phase}:{board_hm}"
        if bf_state.get(guidance_key):
            continue
        db.save_chat_message(role="assistant", content=guidance["message"])
        alerts.append(
            {
                "id": guidance_key,
                "decision_type": "TRANSIT_GUIDANCE",
                "diff_summary": guidance["message"],
                "guidance": guidance,
            }
        )
        bf_state[guidance_key] = db.now_iso()
        changed_bf = True
        transit_notified = True
        break

    # 1. Daily Morning Briefing (07:00~11:00 KST, once per day)
    morning_key = f"morning:{today_str}"
    if 7 <= now_kst.hour <= 11 and not bf_state.get(morning_key) and today_blocks:
        first_blk = today_blocks[0]
        toss_recent = db.get_toss_records(limit=5)
        toss_sum = sum(int(t.get("amount") or 0) for t in toss_recent if str(t.get("created_at") or "")[:10] == today_str)
        brief_msg = (
            f"좋은 아침이에요! 오늘 일정은 총 {len(today_blocks)}건이고, "
            f"첫 일정은 {str(first_blk.get('start_time') or '')[11:16]} **{first_blk.get('title')}** ({first_blk.get('location_name') or '장소 미정'})이에요."
        )
        if toss_sum > 0:
            brief_msg += f"\n오늘 토스 지출 {toss_sum:,}원이 기록돼 있어요."
        db.save_chat_message(role="assistant", content=brief_msg)
        alerts.append({"id": morning_key, "decision_type": "BRIEFING", "diff_summary": brief_msg})
        bf_state[morning_key] = db.now_iso()
        changed_bf = True

    # 1b. Daily Evening Review (20:00~23:30 KST, once per day when today has blocks)
    evening_key = f"evening:{today_str}"
    in_evening_window = (20 <= now_kst.hour < 23) or (
        now_kst.hour == 23 and now_kst.minute <= 30
    )
    if in_evening_window and today_non_travel and not bf_state.get(evening_key):
        done_blocks = [
            b for b in today_non_travel if str(b.get("status") or "").upper() == "COMPLETED"
        ]
        remaining_blocks = [
            b for b in today_non_travel if str(b.get("status") or "").upper() != "COMPLETED"
        ]
        tomorrow_str = (now_kst + timedelta(days=1)).strftime("%Y-%m-%d")
        tomorrow_blocks = [
            b
            for b in db.get_schedule(date=tomorrow_str)
            if b.get("flexibility") != "TRAVEL"
        ]
        tomorrow_blocks.sort(key=lambda x: str(x.get("start_time") or ""))
        lines = [
            f"오늘 하루 정리해드려요. 완료 {len(done_blocks)}건 · 남은 일정 {len(remaining_blocks)}건이에요."
        ]
        for blk in done_blocks:
            lines.append(
                f"✅ 완료: {str(blk.get('start_time') or '')[11:16]} {blk.get('title')}"
            )
        for blk in remaining_blocks:
            lines.append(
                f"⏳ 남음: {str(blk.get('start_time') or '')[11:16]} {blk.get('title')}"
                f" ({blk.get('location_name') or '장소 미정'})"
            )
        if tomorrow_blocks:
            first_tomorrow = tomorrow_blocks[0]
            lines.append(
                f"내일 첫 일정: {str(first_tomorrow.get('start_time') or '')[11:16]} "
                f"{first_tomorrow.get('title')} ({first_tomorrow.get('location_name') or '장소 미정'})"
            )
        evening_msg = "\n".join(lines)
        db.save_chat_message(role="assistant", content=evening_msg)
        alerts.append(
            {"id": evening_key, "decision_type": "EVENING_REVIEW", "diff_summary": evening_msg}
        )
        bf_state[evening_key] = db.now_iso()
        changed_bf = True

    # 1c. Proactive habit & recurring-appointment detection.
    # High-confidence patterns with at least 3 past occurrences are turned into
    # undoable schedule decisions automatically; weaker patterns trigger a
    # once-per-week suggestion so the user can accept them with one tap.
    try:
        habit_result, habit_prefs = _current_habits(now=now_kst.replace(tzinfo=None))
        week_key = (now_kst.date() - timedelta(days=now_kst.weekday())).isoformat()
        for pattern in habit_result.get("patterns", []):
            upcoming = pattern.get("upcoming") or []
            pattern_id = str(pattern.get("pattern_id") or "")
            if not upcoming or not pattern_id:
                continue
            if pattern_id in habit_prefs.get("applied", {}):
                continue
            notice_key = f"habit_notice:{pattern_id}:{week_key}"
            if bf_state.get(notice_key):
                continue
            bf_state[notice_key] = db.now_iso()
            changed_bf = True
            title = str(pattern.get("title") or "반복 일정")
            label = _habit_label(pattern)
            if (
                float(pattern.get("confidence") or 0) >= 0.85
                and int(pattern.get("occurrences") or 0) >= 3
            ):
                decision, created = _create_habit_decision(pattern, approve=True)
                if decision is not None and created:
                    habit_prefs["applied"][pattern_id] = db.now_iso()
                    _save_habit_preferences(habit_prefs)
                    msg = (
                        f"**{title}** 습관을 {label} {pattern.get('start_time')}에 반복 일정으로 "
                        f"감지해서 앞으로 {len(created)}회 자동으로 잡아뒀어요. "
                        "되돌리기로 취소할 수 있어요."
                    )
                    db.save_chat_message(
                        role="assistant",
                        content=msg,
                        attached_decision_id=decision.get("id") or None,
                    )
                    alerts.append(
                        {
                            "id": decision.get("id") or "",
                            "decision_type": "ACTION_PROPOSED",
                            "diff_summary": decision.get("diff_summary") or msg,
                            "reason": decision.get("reason") or "",
                            "reply_draft": decision.get("reply_draft") or "",
                            "after_blocks": decision.get("after_blocks") or [],
                        }
                    )
                    continue
            msg = (
                f"'{title}' 습관을 발견했어요. {label} {pattern.get('start_time')}에 "
                f"{pattern.get('occurrences')}번 반복됐어요. "
                f"앞으로 {len(upcoming)}회 일정으로 잡아둘까요?"
            )
            db.save_chat_message(role="assistant", content=msg)
            alerts.append(
                {
                    "id": notice_key,
                    "decision_type": "HABIT_SUGGESTION",
                    "diff_summary": msg,
                }
            )
    except Exception as exc:
        LOGGER.warning("habit detection tick failed: %s", exc)

    # 2. Pre-departure nudge (10~40 min before next block)
    for blk in ([] if transit_notified else today_blocks):
        st = str(blk.get("start_time") or "")
        if len(st) < 16:
            continue
        try:
            blk_dt = datetime.fromisoformat(st[:19]).replace(tzinfo=timezone(timedelta(hours=9)))
        except Exception:
            continue
        mins_left = (blk_dt - now_kst).total_seconds() / 60.0
        nudge_key = f"dep:{today_str}:{blk.get('id')}"
        if 10.0 <= mins_left <= 45.0 and not bf_state.get(nudge_key) and blk.get("location_name"):
            dest_lbl = str(blk.get("location_name"))
            tr = routing.calculate_naver_route(origin_lbl, dest_lbl, "TRANSIT")
            tx = routing.calculate_naver_route(origin_lbl, dest_lbl, "TAXI")
            ts = tr.get("transit_schedule") or {}
            buses = ", ".join(ts.get("bus_numbers") or ["11번"])
            stop = ts.get("boarding_stop") or f"{origin_lbl} 정류장"
            bus_in = ts.get("next_bus_in_min") or 5
            tr_min = int(tr.get("duration_minutes") or 18)
            tx_min = int(tx.get("duration_minutes") or 12)
            linked_plan = next(
                (
                    block.get("travel_plan") or {}
                    for block in today_all
                    if block.get("id") == f"blk_travel_{blk.get('id')}"
                ),
                {},
            )
            linked_bus = next(
                (leg for leg in (linked_plan.get("legs") or []) if leg.get("type") == "bus"),
                None,
            )
            if linked_plan.get("source") == "naver_transit" and linked_bus:
                buses = ", ".join(linked_plan.get("lines") or [linked_bus.get("line") or "버스"])
                stop = str(linked_bus.get("boarding_stop") or linked_plan.get("boarding_stop") or stop)
                tr_min = int(linked_plan.get("total_minutes") or tr_min)
                try:
                    bus_dt = datetime.fromisoformat(str(linked_bus.get("start_at") or "")[:19]).replace(
                        tzinfo=timezone(timedelta(hours=9))
                    )
                    bus_in = max(0, int(round((bus_dt - now_kst).total_seconds() / 60.0)))
                except Exception:
                    pass
            late_by = max(0, tr_min + int(bus_in) - int(mins_left))
            if late_by > 0:
                nudge_txt = (
                    f"⚠️ **{blk.get('title')}** 시작까지 {int(mins_left)}분 남았는데 지금 버스 타면 약 **{late_by}분 지각**할 수 있어요!\n"
                    f"• 버스: {stop} {buses} ({bus_in}분 후 도착, 약 {tr_min}분 소요)\n"
                    f"• 택시: 약 {tx_min}분 소요\n"
                    f"양해톡 복사용: `지금 이동 중이라 약 {late_by}분 정도 늦을 것 같아요! 최대한 빨리 갈게요.`"
                )
            else:
                nudge_txt = (
                    f"**{blk.get('title')}** 시작까지 {int(mins_left)}분 남았어요! "
                    f"{stop}에서 {buses} 버스가 {bus_in}분 후 도착하고, 택시 타면 약 {tx_min}분 걸려요."
                )
            db.save_chat_message(role="assistant", content=nudge_txt)
            alerts.append({"id": nudge_key, "decision_type": "DEPARTURE_NUDGE", "diff_summary": nudge_txt})
            bf_state[nudge_key] = db.now_iso()
            changed_bf = True
            break

    if onboarding.needs_onboarding() or onboarding.is_active():
        ob_prompt = onboarding.start_prompt()
        if ob_prompt.get("created") and ob_prompt.get("question_text"):
            alerts.append(
                {
                    "id": "persona_ask:onboarding",
                    "decision_type": "PERSONA_ASK",
                    "diff_summary": str(ob_prompt.get("question_text") or ""),
                }
            )
            changed_bf = True

    if changed_bf:
        bf_path.write_text(json.dumps(bf_state, ensure_ascii=False), encoding="utf-8")

    state = get_app_state()
    if alerts:
        events.publish("decision", state)
    return {"ok": True, "processed": len(unprocessed[:5]), "alerts": alerts, "state": state}


_PROACTIVE_ALERT_TITLES: dict[str, str] = {
    "ACTION_PROPOSED": "일정 변경 제안",
    "HOLD": "일정 확인 질문",
    "AUTO_APPLIED": "자동 반영됨 · 되돌리기 가능",
    "BRIEFING": "아침 브리핑",
    "EVENING_REVIEW": "저녁 리뷰",
    "TRANSIT_GUIDANCE": "대중교통 안내",
    "DEPARTURE_NUDGE": "출발 알림",
    "PERSONA_ASK": "프로필 질문",
    "HABIT_SUGGESTION": "새 습관 발견",
    "WEATHER_ADVISORY": "날씨 주의",
    "TRANSIT_DISRUPTION": "교통 지연 감지",
    "TEAM_UPDATE": "팀 일정 조율",
    "EXPENSE_SPLIT": "정산 제안",
    "PACK_ALERT": "에이전트 알림",
}


def _proactive_alert_item(
    *,
    item_id: str,
    kind: str,
    decision_id: str,
    decision_type: str,
    body: str,
    reply_draft: str,
    created_at: str,
    title: str = "",
) -> dict[str, str]:
    return {
        "id": item_id,
        "kind": kind,
        "decision_id": decision_id,
        "decision_type": decision_type,
        "title": title or _PROACTIVE_ALERT_TITLES.get(kind, kind),
        "body": body,
        "reply_draft": reply_draft,
        "created_at": created_at,
    }


@app.get("/api/proactive/alerts")
def api_proactive_alerts(
    since: str | None = Query(default=None),
    run_tick: bool = Query(default=True),
    limit: int = Query(default=20, ge=1, le=50),
    client: str = Query(default="", max_length=40),
    app_version: str = Query(default="", max_length=40),
) -> dict[str, Any]:
    db.set_device_state(
        "proactive_heartbeat",
        {
            "at": db.now_iso(),
            "client": client or "unknown",
            "app_version": app_version or "",
        },
    )
    if since:
        try:
            parsed_since = datetime.fromisoformat(since.strip().replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid since timestamp")
        if parsed_since.tzinfo is not None:
            parsed_since = parsed_since.astimezone().replace(tzinfo=None)
        since_iso = parsed_since.strftime("%Y-%m-%dT%H:%M:%S")
    else:
        since_iso = (datetime.now() - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S")

    processed = 0
    tick_alerts: list[dict[str, Any]] = []
    if run_tick:
        tick_result = _run_background_tick_impl()
        tick_alerts = list(tick_result.get("alerts") or [])
        processed += int(tick_result.get("processed") or 0)
        hook_result = automation.run_cycle(approve_fn=_approve_decision)
        processed += int(hook_result.get("processed") or 0)
        if hook_result.get("changed"):
            _broadcast("automation", get_app_state())

    collected_at = db.now_iso()
    by_id: dict[str, dict[str, str]] = {}

    for alert in tick_alerts:
        if not isinstance(alert, dict):
            continue
        kind = str(alert.get("decision_type") or "").strip().upper()
        alert_id = str(alert.get("id") or "")
        created_at = str(alert.get("created_at") or collected_at)
        if kind in {"ACTION_PROPOSED", "HOLD"}:
            qualifies = (
                alert_id.startswith("dec_")
                or "after_blocks" in alert
                or "reason" in alert
            )
            if not qualifies or not alert_id:
                continue
            by_id[alert_id] = _proactive_alert_item(
                item_id=alert_id,
                kind=kind,
                decision_id=alert_id,
                decision_type=kind,
                body=str(alert.get("diff_summary") or alert.get("reason") or ""),
                reply_draft=str(alert.get("reply_draft") or ""),
                created_at=created_at,
            )
        elif kind in _PROACTIVE_ALERT_TITLES:
            item_id = alert_id or f"{kind}:{created_at}"
            by_id[item_id] = _proactive_alert_item(
                item_id=item_id,
                kind=kind,
                decision_id="",
                decision_type=kind,
                body=str(alert.get("diff_summary") or alert.get("message") or ""),
                reply_draft="",
                created_at=created_at,
            )

    for record in db.get_decisions(limit=50):
        kind = str(record.get("decision_type") or "")
        if kind not in {"ACTION_PROPOSED", "HOLD"}:
            continue
        status = str(record.get("approval_status") or "")
        if kind == "ACTION_PROPOSED" and status != "PENDING":
            continue
        if kind == "HOLD" and status not in {"PENDING", "N/A"}:
            continue
        created_at = str(record.get("created_at") or "")
        if created_at < since_iso:
            continue
        record_id = str(record.get("id") or "")
        if not record_id:
            continue
        by_id[record_id] = _proactive_alert_item(
            item_id=record_id,
            kind=kind,
            decision_id=record_id,
            decision_type=kind,
            body=str(record.get("diff_summary") or record.get("reason") or ""),
            reply_draft=str(record.get("reply_draft") or ""),
            created_at=created_at,
        )

    for action in db.get_action_history(limit=50):
        if action.get("action") != "APPROVED":
            continue
        created_at = str(action.get("created_at") or "")
        if created_at < since_iso:
            continue
        decision_id = str(action.get("decision_id") or "")
        if not decision_id:
            continue
        record = db.get_decision(decision_id)
        if record is None:
            continue
        by_id[decision_id] = _proactive_alert_item(
            item_id=decision_id,
            kind="AUTO_APPLIED",
            decision_id=decision_id,
            decision_type=str(record.get("decision_type") or ""),
            body=str(record.get("diff_summary") or record.get("reason") or ""),
            reply_draft="",
            created_at=created_at or str(record.get("created_at") or ""),
        )

    for alert in db.get_agent_alerts(since=since_iso, limit=50):
        alert_id = str(alert.get("id") or "")
        if not alert_id:
            continue
        kind = str(alert.get("kind") or "PACK_ALERT")
        by_id[alert_id] = _proactive_alert_item(
            item_id=alert_id,
            kind=kind,
            decision_id=str(alert.get("decision_id") or ""),
            decision_type=kind,
            body=str(alert.get("body") or ""),
            reply_draft="",
            created_at=str(alert.get("created_at") or collected_at),
            title=str(alert.get("title") or ""),
        )

    alerts = sorted(
        by_id.values(), key=lambda item: (item["created_at"], item["id"])
    )[:limit]
    cursor = db.now_iso()
    return {"ok": True, "cursor": cursor, "alerts": alerts, "processed": processed}


@app.get("/api/automation")
def api_get_automation() -> dict[str, Any]:
    return {
        "ok": True,
        "config": hooks_store.get_automation_config(),
        "daemon_enabled": settings.AUTOMATION_ENABLED,
        "interval_seconds": settings.AUTOMATION_INTERVAL_SECONDS,
        "events": hooks_store.list_hook_events(limit=20),
    }


@app.patch("/api/automation")
async def api_patch_automation(request: Request) -> dict[str, Any]:
    body = await request.json()
    patch: dict[str, Any] = {}
    if "enabled" in body:
        patch["enabled"] = bool(body["enabled"])
    if "auto_apply" in body:
        patch["auto_apply"] = bool(body["auto_apply"])
    config = hooks_store.update_automation_config(patch)
    return {
        "ok": True,
        "config": config,
        "daemon_enabled": settings.AUTOMATION_ENABLED,
        "events": hooks_store.list_hook_events(limit=20),
    }


@app.post("/api/automation/tick")
def api_automation_tick() -> dict[str, Any]:
    result = _process_hooks_now()
    return {"ok": True, "result": result, "state": get_app_state()}


@app.get("/api/hooks")
def api_get_hooks(limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
    return {
        "ok": True,
        "config": hooks_store.get_automation_config(),
        "events": hooks_store.list_hook_events(limit=limit),
    }


@app.post("/api/hooks/trigger")
async def api_trigger_hook(request: Request) -> dict[str, Any]:
    body = await request.json()
    event_type = str(body.get("event_type") or "external.hook").strip()
    raw_payload = body.get("payload")
    if isinstance(raw_payload, dict):
        payload = raw_payload
    else:
        payload = {
            k: v
            for k, v in body.items()
            if k not in {"event_type", "source", "dedupe_key", "sync"}
        }
    event = hooks_store.enqueue_hook_event(
        event_type=event_type,
        payload=payload,
        source=str(body.get("source") or "external.hook"),
        dedupe_key=str(body.get("dedupe_key") or ""),
    )
    sync = bool(body.get("sync")) or request.query_params.get("sync") in {"1", "true"}
    result = _process_hooks_now() if sync else None
    return {
        "ok": True,
        "event": event,
        "result": result,
        "state": get_app_state(),
    }


def _call_turns_path() -> Path:
    data_dir = db.get_user_data_dir()
    return data_dir / "call_turns.json"


def _load_call_turns_map() -> dict[str, list[dict[str, Any]]]:
    p = _call_turns_path()
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            pass
    return {}


def _save_call_turns(call_id: str, turns: list[dict[str, Any]]) -> None:
    m = _load_call_turns_map()
    m[call_id] = turns
    if len(m) > 50:
        keys = list(m.keys())[-50:]
        m = {k: m[k] for k in keys}
    _call_turns_path().write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")


def _attach_call_turns(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tmap = _load_call_turns_map()
    out = []
    for item in items:
        copy_item = dict(item)
        if copy_item.get("id") in tmap:
            copy_item["turns"] = tmap[copy_item["id"]]
        out.append(copy_item)
    return out


def _diarize_call_with_llm(transcript: str, caller: str) -> list[dict[str, Any]]:
    import re as _re

    try:
        from backend.agent.llm import get_llm, is_live_llm_configured

        if is_live_llm_configured() and transcript.strip():
            llm = get_llm(streaming=False)
            prompt = (
                f"다음은 '나'(사용자)와 '{caller}' 사이의 실제 전화 통화 전사 원문이다.\n"
                "대화 맥락·질문과 대답·호칭·어투를 분석해서 화자를 정확히 구분해 JSON 배열로만 반환하라.\n"
                '형식: [{"speaker":"me"|"caller","text":"발화 내용"}]\n'
                f"원문:\n{transcript}"
            )
            resp = llm.invoke(prompt)
            txt = str(getattr(resp, "content", "") or "")
            m = _re.search(r"\[[\s\S]*\]", txt)
            if m:
                cand = json.loads(m.group(0))
                if isinstance(cand, list):
                    cleaned = []
                    for row in cand:
                        if isinstance(row, dict) and row.get("text"):
                            spk = "me" if row.get("speaker") == "me" else "caller"
                            cleaned.append({"speaker": spk, "text": str(row["text"]).strip()})
                    if cleaned:
                        return cleaned
    except Exception:
        pass
    parts = [p.strip() for p in _re.split(r"(?<=[.?!])\s+|\n+", transcript) if p.strip()]
    if not parts:
        return [{"speaker": "caller", "text": transcript}]
    return [{"speaker": "me" if i % 2 == 1 else "caller", "text": pt} for i, pt in enumerate(parts)]


def _refine_call_turns_with_llm(turns: list[dict[str, Any]], caller: str) -> list[dict[str, Any]]:
    """Keep acoustic speaker labels ('me'/'caller') while fixing Korean STT phonetic typos."""
    import re as _re

    if not turns:
        return turns
    try:
        from backend.agent.llm import get_llm, is_live_llm_configured

        if is_live_llm_configured():
            llm = get_llm(streaming=False)
            payload_in = [{"speaker": t.get("speaker", "caller"), "text": t.get("text", "")} for t in turns[:30]]
            prompt = (
                f"다음은 '나'(me)와 '{caller}'(caller)의 전화 통화 음성인식(STT) 결과다.\n"
                "각 항목의 speaker('me' 또는 'caller')는 실제 음성 주파수로 이미 구분된 것이므로 절대 바꾸지 마라.\n"
                "발음이 비슷해서 잘못 적힌 한국어 오타(예: '잘 된다'→'자야 된다', '계좌랑'→'개쩌는', 띄어쓰기, 구두점)만 문맥에 맞게 자연스럽게 교정해 같은 길이의 JSON 배열로만 반환하라.\n"
                f"입력:\n{json.dumps(payload_in, ensure_ascii=False)}"
            )
            resp = llm.invoke(prompt)
            txt = str(getattr(resp, "content", "") or "")
            m = _re.search(r"\[[\s\S]*\]", txt)
            if m:
                cand = json.loads(m.group(0))
                if isinstance(cand, list) and len(cand) == len(payload_in):
                    refined = []
                    for orig, upd in zip(turns, cand):
                        new_txt = str((upd or {}).get("text") or orig.get("text") or "").strip()
                        refined.append({**orig, "text": new_txt})
                    return refined
    except Exception:
        pass
    return turns


@app.get("/api/voice/profile")
def api_voice_profile() -> dict[str, Any]:
    vp_path = db.get_user_data_dir() / "voice_profile.json"
    if vp_path.exists():
        try:
            d = json.loads(vp_path.read_text(encoding="utf-8", errors="ignore"))
            return {"ok": True, "enrolled": True, "f0_hz": d.get("f0_hz", 0.0), "updated_at": d.get("updated_at", "")}
        except Exception:
            pass
    return {"ok": True, "enrolled": False, "f0_hz": 0.0, "updated_at": ""}


@app.post("/api/voice/enroll")
async def api_voice_enroll(request: Request) -> dict[str, Any]:
    import os
    form = await request.form()
    upload = form.get("file")
    raw_bytes = await upload.read() if upload and hasattr(upload, "read") else b""
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="에브리타임 시간표 사진을 올려주세요.")
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="음성 파일이 비어 있어요.")
    filename = getattr(upload, "filename", "voice_enroll.webm") if upload else "voice_enroll.webm"
    mime_type = getattr(upload, "content_type", None) or "audio/webm"
    vp_path = db.get_user_data_dir() / "voice_profile.json"
    local_stt_url = os.getenv("LOCAL_STT_URL", "http://127.0.0.1:9001/transcribe").strip()
    enroll_url = local_stt_url.replace("/transcribe", "/enroll") if local_stt_url else ""
    saved_obj: dict[str, Any] = {
        "enrolled": True,
        "f0_hz": 0.0,
        "embedding": [],
        "updated_at": db.now_iso(),
    }
    if enroll_url:
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(enroll_url, files={"file": (filename, raw_bytes, mime_type)})
                if resp.status_code == 200:
                    j = resp.json()
                    if j.get("ok") and j.get("embedding"):
                        saved_obj["embedding"] = j["embedding"]
                        saved_obj["f0_hz"] = float(j.get("f0_hz") or 0.0)
        except Exception:
            pass
    vp_path.write_text(json.dumps(saved_obj, ensure_ascii=False), encoding="utf-8")
    _broadcast("voice_profile")
    return {"ok": True, "enrolled": True, "f0_hz": saved_obj["f0_hz"], "has_embedding": bool(saved_obj["embedding"]), "state": get_app_state()}


_CALL_JOBS: dict[str, dict[str, Any]] = {}
_CALL_JOBS_LOCK = threading.Lock()


def _update_call_job(job_id: str, **fields: Any) -> None:
    with _CALL_JOBS_LOCK:
        job = _CALL_JOBS.get(job_id)
        if job is not None:
            job.update(fields)


def _complete_call_upload(
    *,
    caller: str,
    filename: str,
    duration_sec: int,
    transcript: str,
    stt_turns: list[dict[str, Any]],
    raw_size: int,
) -> dict[str, Any]:
    if not transcript:
        if raw_size:
            transcript = (
                f"통화 녹음 수신됨 ({filename}, {raw_size // 1024}KB) — "
                "STT 응답이 없어 원문을 전사하지 못했습니다."
            )
        else:
            transcript = f"오늘 저녁 7시에 신부동 터미널에서 만나기로 했어 ({filename})"

    db.set_plugin_installed("call-recorder", True)
    decision = _ingest_single_notification(
        {
            "package_name": "com.android.phone",
            "room_title": f"통화 · {caller}",
            "sender": caller,
            "text": transcript,
            "timestamp": db.now_iso(),
        }
    )
    summary = decision.get("diff_summary") or decision.get("reason") or decision.get("decision_type") or "필사 완료"
    if not stt_turns:
        stt_turns = _diarize_call_with_llm(transcript, caller)
    else:
        stt_turns = _refine_call_turns_with_llm(stt_turns, caller)
        transcript = " ".join(str(t.get("text") or "") for t in stt_turns).strip() or transcript
    saved = db.save_call_transcript(
        {
            "caller": caller,
            "duration_sec": duration_sec,
            "transcript_text": transcript,
            "extracted_summary": str(summary),
        }
    )
    _save_call_turns(saved["id"], stt_turns)
    saved["turns"] = stt_turns
    _record_saved_file(filename, f"통화 녹음 · {caller}", transcript)
    formatted_turns = "\n".join(
        f"{'나' if t.get('speaker') == 'me' else caller}: {t.get('text')}" for t in stt_turns[:8]
    )
    if decision.get("decision_type") in ("SILENT", "NO_CHANGE") and any(
        k in transcript for k in ("시", "내일", "모레", "오늘", "만나", "약속", "회의", "미팅", "저녁", "점심")
    ):
        db.save_chat_message(
            role="assistant",
            content=f"방금 **{caller}**님 통화 전사에서 일정 후보를 찾았어요:\n[CALL_DIALOGUE:{caller}]\n{formatted_turns}\n[/CALL_DIALOGUE]\n이 내용으로 바로 시간표에 잡을까요?",
        )
    else:
        db.save_chat_message(
            role="assistant",
            content=f"방금 **{caller}**님 통화 내용을 화자별로 정리했어요:\n[CALL_DIALOGUE:{caller}]\n{formatted_turns}\n[/CALL_DIALOGUE]",
        )
    state = get_app_state()
    events.publish("schedule", state)
    return {"ok": True, "transcript": saved, "decision": decision, "state": state}


async def _transcribe_call_audio(
    raw_bytes: bytes, filename: str, mime_type: str
) -> tuple[str, list[dict[str, Any]]]:
    transcript = ""
    stt_turns: list[dict[str, Any]] = []
    # Local GPU STT can legitimately take minutes for an 11-minute call.
    local_timeout = float(os.getenv("LOCAL_STT_TIMEOUT_SECONDS", "900"))
    cloud_timeout = float(os.getenv("CLOUD_STT_TIMEOUT_SECONDS", "120"))
    local_stt_url = os.getenv("LOCAL_STT_URL", "http://127.0.0.1:9001/transcribe").strip()
    if local_stt_url:
        try:
            vp_data: dict[str, Any] = {}
            vp_path = db.get_user_data_dir() / "voice_profile.json"
            if vp_path.exists():
                try:
                    vp_data = json.loads(vp_path.read_text(encoding="utf-8", errors="ignore"))
                except Exception:
                    vp_data = {}
            stt_form: dict[str, str] = {"language": "ko"}
            if isinstance(vp_data.get("embedding"), list) and vp_data["embedding"]:
                stt_form["me_embedding"] = json.dumps(vp_data["embedding"])
                stt_form["me_f0"] = str(vp_data.get("f0_hz") or 0.0)
            async with httpx.AsyncClient(timeout=local_timeout) as client:
                resp = await client.post(
                    local_stt_url,
                    data=stt_form,
                    files={"file": (filename, raw_bytes, mime_type)},
                )
                if resp.status_code == 200:
                    j = resp.json()
                    transcript = str(j.get("text") or "").strip()
                    if isinstance(j.get("turns"), list):
                        stt_turns = j["turns"]
        except Exception as exc:
            LOGGER.warning("local STT failed for %s: %s", filename, exc)

    oai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not transcript and oai_key:
        try:
            async with httpx.AsyncClient(timeout=cloud_timeout) as client:
                resp = await client.post(
                    "https://api.openai.com/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {oai_key}"},
                    data={"model": "whisper-1", "language": "ko"},
                    files={"file": (filename, raw_bytes, mime_type)},
                )
                if resp.status_code == 200:
                    transcript = str(resp.json().get("text") or "").strip()
        except Exception as exc:
            LOGGER.warning("OpenAI STT failed for %s: %s", filename, exc)

    if not transcript:
        groq_key = os.getenv("GROQ_API_KEY", "").strip()
        if groq_key:
            try:
                async with httpx.AsyncClient(timeout=cloud_timeout) as client:
                    resp = await client.post(
                        "https://api.groq.com/openai/v1/audio/transcriptions",
                        headers={"Authorization": f"Bearer {groq_key}"},
                        data={"model": "whisper-large-v3-turbo", "language": "ko"},
                        files={"file": (filename, raw_bytes, mime_type)},
                    )
                    if resp.status_code == 200:
                        transcript = str(resp.json().get("text") or "").strip()
            except Exception as exc:
                LOGGER.warning("Groq STT failed for %s: %s", filename, exc)

    if not transcript:
        gem_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
        if gem_key:
            import base64
            try:
                b64_audio = base64.b64encode(raw_bytes).decode("ascii")
                async with httpx.AsyncClient(timeout=cloud_timeout) as client:
                    resp = await client.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gem_key}",
                        json={
                            "contents": [{
                                "parts": [
                                    {"text": "이 통화 녹음 오디오를 한국어로 정확히 전사해줘. 다른 설명 없이 통화 대화 원문만 출력해."},
                                    {"inline_data": {"mime_type": mime_type, "data": b64_audio}},
                                ]
                            }]
                        },
                    )
                    if resp.status_code == 200:
                        cands = resp.json().get("candidates") or []
                        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                        transcript = "".join(str(p.get("text") or "") for p in parts).strip()
            except Exception as exc:
                LOGGER.warning("Gemini STT failed for %s: %s", filename, exc)
    return transcript, stt_turns


def _run_call_upload_job(
    job_id: str,
    user_id: str | None,
    caller: str,
    filename: str,
    mime_type: str,
    duration_sec: int,
    raw_bytes: bytes,
) -> None:
    ctx_tok = db.set_current_user_id(user_id)
    try:
        _update_call_job(job_id, status="RUNNING", started_at=db.now_iso())
        transcript, stt_turns = asyncio.run(
            _transcribe_call_audio(raw_bytes, filename, mime_type)
        )
        result = _complete_call_upload(
            caller=caller,
            filename=filename,
            duration_sec=duration_sec,
            transcript=transcript,
            stt_turns=stt_turns,
            raw_size=len(raw_bytes),
        )
        _update_call_job(
            job_id,
            status="DONE",
            finished_at=db.now_iso(),
            result=result,
        )
    except Exception as exc:
        LOGGER.exception("call transcription job %s failed", job_id)
        _update_call_job(
            job_id,
            status="ERROR",
            finished_at=db.now_iso(),
            error=f"{type(exc).__name__}: {exc}",
        )
    finally:
        db.reset_current_user_id(ctx_tok)


@app.post("/api/plugins/call/upload")
async def api_call_upload(request: Request) -> dict[str, Any]:
    form = await request.form()
    upload = form.get("file")
    caller = str(form.get("caller") or "").strip()
    filename = getattr(upload, "filename", "call_recording.m4a") if upload else "call_recording.m4a"
    if caller in ("", "통화 상대", "민수"):
        m_fn = re.match(r"^(?:통화\s+)?([^_\d.]+)", Path(filename).stem)
        if m_fn and m_fn.group(1).strip():
            caller = m_fn.group(1).strip()
    caller = caller or "통화 상대"
    manual_text = str(form.get("transcript_text") or "").strip()
    duration_sec = int(float(form.get("duration_sec") or 0))
    raw_bytes = await upload.read() if upload and hasattr(upload, "read") else b""
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="통화 녹음 파일이 비어 있어요.")
    calls_dir = db.get_user_data_dir() / "calls"
    calls_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    (calls_dir / safe_name).write_bytes(raw_bytes)

    if manual_text:
        return _complete_call_upload(
            caller=caller,
            filename=filename,
            duration_sec=duration_sec,
            transcript=manual_text,
            stt_turns=[],
            raw_size=len(raw_bytes),
        )

    mime_type = getattr(upload, "content_type", None) or "audio/mp4"
    job_id = f"calljob_{uuid.uuid4().hex[:12]}"
    now_iso = db.now_iso()
    with _CALL_JOBS_LOCK:
        # Keep the job map bounded; completed jobs are tiny except for the result.
        if len(_CALL_JOBS) > 100:
            finished = [
                (jid, job.get("finished_at") or job.get("created_at") or "")
                for jid, job in _CALL_JOBS.items()
                if job.get("status") in {"DONE", "ERROR"}
            ]
            for jid, _ in sorted(finished, key=lambda pair: pair[1])[:50]:
                _CALL_JOBS.pop(jid, None)
        _CALL_JOBS[job_id] = {
            "job_id": job_id,
            "user_id": db.get_current_user_id() or "",
            "caller": caller,
            "filename": safe_name,
            "status": "PENDING",
            "created_at": now_iso,
            "started_at": "",
            "finished_at": "",
            "error": "",
            "result": None,
        }
    thread = threading.Thread(
        target=_run_call_upload_job,
        args=(
            job_id,
            db.get_current_user_id(),
            caller,
            safe_name,
            mime_type,
            duration_sec,
            raw_bytes,
        ),
        name=f"call-stt-{job_id}",
        daemon=True,
    )
    thread.start()
    return {
        "ok": True,
        "pending": True,
        "job_id": job_id,
        "caller": caller,
        "message": "통화 전사를 백그라운드에서 진행 중입니다.",
    }


@app.get("/api/plugins/call/jobs/{job_id}")
def api_call_job(job_id: str) -> dict[str, Any]:
    with _CALL_JOBS_LOCK:
        job = dict(_CALL_JOBS.get(job_id) or {})
    if not job:
        raise HTTPException(status_code=404, detail="Call transcription job not found")
    owner = job.get("user_id") or ""
    current = db.get_current_user_id() or ""
    if owner != current:
        raise HTTPException(status_code=404, detail="Call transcription job not found")
    return {
        "ok": True,
        "job_id": job_id,
        "status": job.get("status") or "PENDING",
        "caller": job.get("caller") or "",
        "error": job.get("error") or "",
        "created_at": job.get("created_at") or "",
        "started_at": job.get("started_at") or "",
        "finished_at": job.get("finished_at") or "",
        "result": job.get("result"),
    }


def _app_log_file() -> Path:
    data_dir = db.get_user_data_dir()
    return data_dir / "app_logs.jsonl"


_APP_LOG_MAX_BYTES = 1_000_000
_APP_LOG_BACKUPS = 3


def _rotate_app_log(log_path: Path) -> None:
    try:
        if not log_path.exists() or log_path.stat().st_size < _APP_LOG_MAX_BYTES:
            return
    except OSError:
        return
    try:
        oldest = log_path.with_name(log_path.name + f".{_APP_LOG_BACKUPS}")
        if oldest.exists():
            oldest.unlink()
        for index in range(_APP_LOG_BACKUPS - 1, 0, -1):
            src = log_path.with_name(log_path.name + f".{index}")
            dst = log_path.with_name(log_path.name + f".{index + 1}")
            if src.exists():
                src.replace(dst)
        log_path.replace(log_path.with_name(log_path.name + ".1"))
    except OSError:
        pass


@app.post("/api/app-logs")
async def api_post_app_logs(request: Request) -> dict[str, Any]:
    import json

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    items = payload.get("logs") if isinstance(payload, dict) and isinstance(payload.get("logs"), list) else [payload]
    log_path = _app_log_file()
    _rotate_app_log(log_path)
    written = 0
    with log_path.open("a", encoding="utf-8") as fp:
        for item in items:
            if not isinstance(item, dict):
                continue
            message = _TOKEN_QUERY_RE.sub(r"\1***", str(item.get("message") or ""))[:2000]
            row = {
                "server_ts": db.now_iso(),
                "client_ts": str(item.get("ts") or ""),
                "source": str(item.get("source") or "android"),
                "level": str(item.get("level") or "INFO"),
                "tag": str(item.get("tag") or "PulseRoute"),
                "message": message,
                "device": str(item.get("device") or ""),
            }
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
            written += 1
    return {"ok": True, "written": written}


@app.get("/api/app-logs")
def api_get_app_logs(limit: int = 100) -> dict[str, Any]:
    import json

    log_path = _app_log_file()
    if not log_path.exists():
        return {"ok": True, "logs": []}
    lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    tail = lines[-max(1, min(limit, 500)):]
    parsed = []
    for ln in tail:
        try:
            parsed.append(json.loads(ln))
        except Exception:
            pass
    return {"ok": True, "count": len(parsed), "logs": parsed}


@app.get("/api/files/search")
def api_search_saved_files(q: str = "") -> dict[str, Any]:
    from backend.agent.tools import search_saved_files

    result = search_saved_files.invoke({"query": q})
    return {"ok": True, **result}


@app.post("/api/schedule/late-rescue")
def api_late_rescue() -> dict[str, Any]:
    """Recalculate next appointment ETA by transit vs taxi and draft a late apology message."""
    from datetime import datetime, timedelta, timezone

    now_kst = datetime.now(timezone(timedelta(hours=9)))
    today_str = now_kst.strftime("%Y-%m-%d")
    upcoming = [
        b for b in db.get_schedule(date=today_str)
        if b.get("flexibility") != "TRAVEL" and b.get("status") != "COMPLETED" and b.get("location_name")
    ]
    upcoming.sort(key=lambda x: str(x.get("start_time") or ""))
    target = upcoming[0] if upcoming else None

    loc = db.get_device_location()
    origin_lbl = (loc.get("label") if loc else None) or "현재 위치"
    dest_lbl = str((target or {}).get("location_name") or "신부동 터미널")
    tr = routing.calculate_naver_route(origin_lbl, dest_lbl, "TRANSIT")
    tx = routing.calculate_naver_route(origin_lbl, dest_lbl, "TAXI")
    tr_min = int(tr.get("duration_minutes") or 28)
    tx_min = int(tx.get("duration_minutes") or 14)
    tx_eta = (now_kst + timedelta(minutes=tx_min)).strftime("%H:%M")
    tr_eta = (now_kst + timedelta(minutes=tr_min)).strftime("%H:%M")

    title = str((target or {}).get("title") or "다음 약속")
    profile = db.get_active_profile() or {}
    polite = profile.get("tone") == "polite"
    draft = (
        f"죄송해요, 이동이 조금 늦어져서 지금 택시로 이동 중이에요. {tx_eta}쯤 도착할 것 같습니다!"
        if polite
        else f"미안! 조금 늦어져서 지금 바로 택시 타고 가고 있어. {tx_eta}쯤 도착할 듯!"
    )
    msg_text = (
        f"**{title}** ({dest_lbl}) 기준 지금 출발하면 대중교통 약 {tr_min}분({tr_eta} 도착), "
        f"택시는 약 {tx_min}분({tx_eta} 도착) 걸려요. 지각 양해 톡 초안도 준비해뒀어요!"
    )
    db.save_chat_message(role="assistant", content=msg_text)
    state = get_app_state()
    events.publish("chat", state)
    return {
        "ok": True,
        "rescue": {
            "title": title,
            "destination": dest_lbl,
            "transit_min": tr_min,
            "transit_eta": tr_eta,
            "taxi_min": tx_min,
            "taxi_eta": tx_eta,
            "reply_draft": draft,
        },
        "state": state,
    }


@app.post("/api/web/summarize")
async def api_web_summarize(request: Request) -> dict[str, Any]:
    import re as _re

    body = await request.json()
    url = str(body.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="유효한 http/https URL이 필요합니다.")
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0 PulseRoute/1.0"})
            html = resp.text[:60000]
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"페이지 읽기 실패: {exc}")

    title_m = _re.search(r"<title[^>]*>([\s\S]*?)</title>", html, _re.IGNORECASE)
    title = _re.sub(r"\s+", " ", title_m.group(1)).strip() if title_m else url
    cleaned = _re.sub(r"<(script|style|noscript)[^>]*>[\s\S]*?</\1>", " ", html, flags=_re.IGNORECASE)
    cleaned = _re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = _re.sub(r"\s+", " ", cleaned).strip()
    summary = cleaned[:450]
    _record_saved_file(title[:60], "웹 링크 요약", summary)
    return {"ok": True, "url": url, "title": title, "summary": summary}


@app.get("/api/plugins/toss/settlement")
def api_toss_settlement(people: int = 2) -> dict[str, Any]:
    n = max(1, min(int(people or 2), 20))
    records = db.get_toss_records(limit=20)
    today_str = db.today_str()
    today_recs = [r for r in records if str(r.get("created_at") or "")[:10] == today_str]
    target_recs = today_recs or records[:5]
    total = sum(int(r.get("amount") or 0) for r in target_recs)
    per_person = round(total / n) if n else total
    merchants = ", ".join(str(r.get("merchant") or "결제") for r in target_recs[:4]) or "모임 지출"
    draft = f"오늘 {merchants} 총 {total:,}원 나왔어요! {n}명 나누면 1인당 {per_person:,}원이에요."
    return {
        "ok": True,
        "total": total,
        "people": n,
        "per_person": per_person,
        "merchants": merchants,
        "draft": draft,
    }


@app.get("/api/plugins/weather")
async def api_plugin_weather() -> dict[str, Any]:
    loc = db.get_device_location() or {}
    lat = float(loc.get("lat") or 36.8358)
    lng = float(loc.get("lng") or 127.1476)
    label = str(loc.get("label") or "현재 위치")
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lng,
                    "current": "temperature_2m,precipitation,weather_code",
                    "hourly": "precipitation_probability",
                    "forecast_days": 1,
                    "timezone": "Asia/Seoul",
                },
            )
            data = resp.json()
            cur = data.get("current") or {}
            temp = cur.get("temperature_2m")
            precip = float(cur.get("precipitation") or 0)
            probs = (data.get("hourly") or {}).get("precipitation_probability") or [0]
            max_prob = max(int(p or 0) for p in probs[:12])
            umbrella = precip > 0 or max_prob >= 40
            tip = "비 소식이 있어 우산 챙기시고, 급하면 택시 이동을 추천해요." if umbrella else "비 소식 없이 외출하기 좋은 날씨예요."
            return {
                "ok": True,
                "label": label,
                "temp_c": temp,
                "max_rain_prob": max_prob,
                "umbrella": umbrella,
                "tip": tip,
            }
    except Exception as exc:
        return {
            "ok": True,
            "label": label,
            "temp_c": None,
            "max_rain_prob": 0,
            "umbrella": False,
            "tip": f"날씨 조회 대기 중 ({exc})",
        }


def _parcel_store_path() -> Path:
    data_dir = db.get_user_data_dir()
    return data_dir / "parcels.json"


@app.get("/api/plugins/parcel/list")
def api_parcel_list() -> dict[str, Any]:
    p = _parcel_store_path()
    items: list[dict[str, Any]] = []
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(loaded, list):
                items = loaded
        except Exception:
            items = []
    return {"ok": True, "parcels": items}


@app.post("/api/plugins/parcel/add")
async def api_parcel_add(request: Request) -> dict[str, Any]:
    body = await request.json()
    carrier = str(body.get("carrier") or "CJ대한통운").strip()
    tracking = str(body.get("tracking_no") or "").strip()
    memo = str(body.get("memo") or "택배 도착 예정").strip()
    if not tracking:
        raise HTTPException(status_code=400, detail="운송장 번호가 필요합니다.")
    p = _parcel_store_path()
    items = api_parcel_list()["parcels"]
    entry = {
        "carrier": carrier,
        "tracking_no": tracking,
        "memo": memo,
        "status": "배송 추적 중",
        "added_at": db.now_iso(),
    }
    items.insert(0, entry)
    p.write_text(json.dumps(items[:20], ensure_ascii=False, indent=2), encoding="utf-8")
    db.set_plugin_installed("parcel-tracker", True)
    return {"ok": True, "parcel": entry, "parcels": items[:20]}


def _plugin_cfg_path() -> Path:
    data_dir = db.get_user_data_dir()
    return data_dir / "plugin_configs.json"


def _load_plugin_cfg() -> dict[str, Any]:
    p = _plugin_cfg_path()
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            pass
    return {}


def _save_plugin_cfg(cfg: dict[str, Any]) -> None:
    _plugin_cfg_path().write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


@app.post("/api/plugins/gcal/sync")
async def api_gcal_sync(request: Request) -> dict[str, Any]:
    body = await request.json()
    ics_url = str(body.get("ics_url") or "").strip()
    ics_text = str(body.get("ics_text") or "").strip()
    cfg = _load_plugin_cfg()
    if ics_url:
        cfg["gcal_ics_url"] = ics_url
        _save_plugin_cfg(cfg)
    else:
        ics_url = str(cfg.get("gcal_ics_url") or "").strip()

    result: dict[str, Any] = {
        "ok": True,
        "synced_count": 0,
        "created": 0,
        "updated": 0,
        "deleted": 0,
        "skipped": 0,
    }
    if not ics_text and ics_url.startswith(("http://", "https://")):
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                response = await client.get(ics_url)
                response.raise_for_status()
                ics_text = response.text
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"ICS 가져오기 실패: {exc}")
    if ics_text:
        try:
            result = calendar_sync.import_ics(ics_text, source="gcal")
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"ICS 동기화 실패: {exc}")

    db.set_plugin_installed("google-calendar", True)
    state = get_app_state()
    events.publish("schedule", state)
    return {**result, "ics_url": ics_url, "state": state}


@app.post("/api/plugins/notion/sync")
async def api_notion_sync(request: Request) -> dict[str, Any]:
    body = await request.json()
    token = str(body.get("token") or "").strip()
    db_id = str(body.get("database_id") or "").strip()
    cfg = _load_plugin_cfg()
    if token:
        cfg["notion_token"] = token
    if db_id:
        cfg["notion_db_id"] = db_id
    if token or db_id:
        _save_plugin_cfg(cfg)
    token = token or str(cfg.get("notion_token") or "").strip()
    db_id = db_id or str(cfg.get("notion_db_id") or "").strip()

    if not token or not db_id:
        raise HTTPException(status_code=400, detail="Notion Integration Token과 Database ID를 입력해 주세요.")

    pages: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"https://api.notion.com/v1/databases/{db_id}/query",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Notion-Version": "2022-06-28",
                    "Content-Type": "application/json",
                },
                json={"page_size": 10},
            )
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail=f"Notion API 오류 ({resp.status_code}): {resp.text[:160]}")
            for row in resp.json().get("results") or []:
                props = row.get("properties") or {}
                title_txt = ""
                for pval in props.values():
                    if isinstance(pval, dict) and pval.get("type") == "title":
                        title_txt = "".join(t.get("plain_text", "") for t in (pval.get("title") or []))
                        break
                if title_txt:
                    pages.append({"id": row.get("id"), "title": title_txt})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Notion 연동 실패: {exc}")

    db.set_plugin_installed("notion-sync", True)
    return {"ok": True, "count": len(pages), "pages": pages}


def _find_free_slot(date_str: str, duration_min: int) -> tuple[str, str] | None:
    blocks = [b for b in db.get_schedule(date=date_str) if b.get("flexibility") != "TRAVEL"]
    busy: list[tuple[int, int]] = []
    for b in blocks:
        st, et = str(b.get("start_time") or ""), str(b.get("end_time") or "")
        if len(st) >= 16 and len(et) >= 16:
            try:
                sh, sm = int(st[11:13]), int(st[14:16])
                eh, em = int(et[11:13]), int(et[14:16])
                busy.append((sh * 60 + sm, eh * 60 + em))
            except ValueError:
                pass
    busy.sort()
    day_start, day_end = 9 * 60, 22 * 60
    cur = day_start
    for bs, be in busy:
        if bs - cur >= duration_min + 10:
            s_min = cur + (10 if cur > day_start else 0)
            e_min = s_min + duration_min
            if e_min <= bs:
                return f"{s_min // 60:02d}:{s_min % 60:02d}", f"{e_min // 60:02d}:{e_min % 60:02d}"
        cur = max(cur, be)
    if day_end - cur >= duration_min + 10:
        s_min = cur + (10 if cur > day_start else 0)
        e_min = s_min + duration_min
        if e_min <= day_end:
            return f"{s_min // 60:02d}:{s_min % 60:02d}", f"{e_min // 60:02d}:{e_min % 60:02d}"
    return None


@app.post("/api/schedule/timebox")
async def api_schedule_timebox(request: Request) -> dict[str, Any]:
    body = await request.json()
    title = str(body.get("title") or "집중 할 일").strip() or "집중 할 일"
    duration_min = max(15, min(240, int(body.get("duration_min") or 60)))
    date_str = str(body.get("date") or db.today_str()).strip() or db.today_str()
    slot = _find_free_slot(date_str, duration_min)
    if not slot:
        raise HTTPException(status_code=409, detail=f"{date_str}에 {duration_min}분 빈 시간이 없어요.")
    s_hhmm, e_hhmm = slot
    blk = db.create_schedule_block({
        "date": date_str,
        "title": title,
        "start_time": f"{date_str}T{s_hhmm}:00",
        "end_time": f"{date_str}T{e_hhmm}:00",
        "flexibility": "SOFT",
        "location_name": "자유 장소",
        "related_room": "TIMEBOX",
    })
    db.save_chat_message(
        role="assistant",
        content=f"공강/빈 시간에 **{title}** ({date_str} {s_hhmm}~{e_hhmm}) 일정을 자동 배치했어요!",
    )
    _broadcast("schedule")
    return {"ok": True, "block": blk, "slot": f"{s_hhmm}~{e_hhmm}", "state": get_app_state()}


@app.post("/api/schedule/recurring")
async def api_schedule_recurring(request: Request) -> dict[str, Any]:
    from datetime import datetime, timedelta
    body = await request.json()
    title = str(body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    wd_raw = body.get("weekday", 0)
    wd_map = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}
    if isinstance(wd_raw, str):
        wd_idx = wd_map.get(wd_raw.strip().rstrip("요일"), 0)
    else:
        wd_idx = int(wd_raw) % 7
    st_hhmm = str(body.get("start_time") or "10:00").strip()[:5]
    et_hhmm = str(body.get("end_time") or "11:00").strip()[:5]
    loc_name = str(body.get("location_name") or "미정").strip() or "미정"
    weeks = max(1, min(12, int(body.get("weeks") or 4)))
    if routing.place_validation_active():
        loc_name, lat, lng = _resolve_live_place_or_400(loc_name)
    else:
        lat, lng = routing.resolve_coord(loc_name)
    today_dt = datetime.now()
    delta = (wd_idx - today_dt.weekday()) % 7
    first_dt = today_dt + timedelta(days=delta)
    created = []
    existing = db.get_schedule()
    for w in range(weeks):
        d_str = (first_dt + timedelta(days=7 * w)).strftime("%Y-%m-%d")
        if any(b.get("date") == d_str and b.get("title") == title and str(b.get("start_time", "")).endswith(f"{st_hhmm}:00") for b in existing):
            continue
        created.append(db.create_schedule_block({
            "date": d_str,
            "title": title,
            "start_time": f"{d_str}T{st_hhmm}:00",
            "end_time": f"{d_str}T{et_hhmm}:00",
            "flexibility": "HARD",
            "location_name": loc_name,
            "lat": lat,
            "lng": lng,
            "status": "CONFIRMED",
            "related_room": "WEEKLY_ROUTINE",
        }))
    db.save_chat_message(
        role="assistant",
        content=f"매주 **{'월화수목금토일'[wd_idx]}요일 {st_hhmm}~{et_hhmm}** '{title}' 일정을 앞으로 {weeks}주치({len(created)}건) 자동 등록했어요!",
    )
    _broadcast("schedule")
    return {"ok": True, "created_count": len(created), "blocks": created, "state": get_app_state()}


def _share_links_path() -> Path:
    base = settings.resolved_db_path.parent
    base.mkdir(parents=True, exist_ok=True)
    return base / "share_links.json"


def _load_share_links() -> dict[str, Any]:
    p = _share_links_path()
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


@app.post("/api/share/create")
def api_share_create(request: Request) -> dict[str, Any]:
    import secrets
    token = secrets.token_urlsafe(8)
    links = _load_share_links()
    persona = db.get_user_persona()
    owner_name = persona.get("name") or "친구"
    links[token] = {
        "user_id": db.get_current_user_id(),
        "owner_name": owner_name,
        "created_at": db.now_iso(),
    }
    _share_links_path().write_text(json.dumps(links, ensure_ascii=False, indent=2), encoding="utf-8")
    base_url = str(request.base_url).rstrip("/")
    return {"ok": True, "token": token, "url": f"{base_url}/share/{token}"}


@app.get("/share/{token}", response_class=HTMLResponse)
def api_share_page(token: str) -> HTMLResponse:
    from datetime import datetime, timedelta
    links = _load_share_links()
    info = links.get(token)
    if not info:
        return HTMLResponse("<h3>만료되었거나 존재하지 않는 공유 링크입니다.</h3>", status_code=404)
    ctx_tok = db.set_current_user_id(info.get("user_id"))
    try:
        days_html = []
        base_dt = datetime.now()
        for off in range(3):
            d_str = (base_dt + timedelta(days=off)).strftime("%Y-%m-%d")
            blocks = [b for b in db.get_schedule(date=d_str) if b.get("flexibility") != "TRAVEL"]
            busy_hours: set[int] = set()
            for b in blocks:
                st, et = str(b.get("start_time") or ""), str(b.get("end_time") or "")
                if len(st) >= 13 and len(et) >= 13:
                    try:
                        sh, eh = int(st[11:13]), int(et[11:13]) + (1 if int(et[14:16]) > 0 else 0)
                        for h in range(sh, eh):
                            busy_hours.add(h)
                    except ValueError:
                        pass
            btns = []
            for h in range(10, 22):
                is_busy = h in busy_hours
                cls = "slot busy" if is_busy else "slot free"
                dis = "disabled" if is_busy else ""
                lbl = f"{h:02d}:00" + (" (바쁨)" if is_busy else " 가능")
                btns.append(f'<button type="button" class="{cls}" {dis} onclick="pickSlot(\'{d_str}\',\'{h:02d}:00\',this)">{lbl}</button>')
            days_html.append(f'<div class="day"><h4>{d_str}</h4><div class="grid">{"".join(btns)}</div></div>')
    finally:
        db.reset_current_user_id(ctx_tok)
    owner = info.get("owner_name") or "친구"
    html = f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{owner}님의 가능한 시간</title>
<style>body{{font-family:sans-serif;background:#f6f5f2;margin:0;padding:18px;color:#17140f}}.card{{max-width:440px;margin:0 auto;background:#fff;border-radius:20px;padding:18px;box-shadow:0 8px 24px rgba(0,0,0,.06)}}.grid{{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px}}.slot{{min-height:40px;border-radius:11px;border:1px solid #e5e2dc;font-weight:700;font-size:12px;cursor:pointer}}.slot.free{{background:#fff;color:#17140f}}.slot.free.active{{background:#17140f;color:#fff}}.slot.busy{{background:#f0eee9;color:#a09a90;cursor:not-allowed}}input{{width:100%;box-sizing:border-box;min-height:42px;border-radius:12px;border:1px solid #ddd;padding:0 12px;margin:10px 0}}.send{{width:100%;min-height:44px;border:0;border-radius:13px;background:#17140f;color:#fff;font-weight:700;font-size:14px;cursor:pointer}}</style></head>
<body><div class="card"><h2>{owner}님의 빈 시간표</h2><p style="font-size:13px;color:#666">상세 일정은 가려지고 가능한 시간만 표시돼요. 원하는 시간을 눌러 약속을 제안해 보세요.</p>
{''.join(days_html)}
<input id="fname" placeholder="내 이름 (예: 지언)" />
<input id="ftitle" placeholder="무슨 약속인가요? (예: 저녁 식사)" />
<button class="send" onclick="sendProp()">이 시간으로 약속 제안하기</button>
<p id="msg" style="font-size:13px;font-weight:700;margin-top:10px"></p></div>
<script>
let selDate='', selTime='';
function pickSlot(d,t,el){{selDate=d;selTime=t;document.querySelectorAll('.slot.free').forEach(b=>b.classList.remove('active'));el.classList.add('active');}}
async function sendProp(){{
  if(!selDate||!selTime)return alert('가능한 시간을 먼저 선택해 주세요!');
  const r=await fetch('/api/share/{token}/propose',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{date:selDate,time:selTime,sender_name:document.getElementById('fname').value,title:document.getElementById('ftitle').value}})}});
  const j=await r.json();
  document.getElementById('msg').textContent=j.ok?'하루에게 약속 제안을 전달했어요!':'오류가 발생했어요.';
}}
</script></body></html>"""
    return HTMLResponse(html)


@app.post("/api/share/{token}/propose")
async def api_share_propose(token: str, request: Request) -> dict[str, Any]:
    links = _load_share_links()
    info = links.get(token)
    if not info:
        raise HTTPException(status_code=404, detail="invalid share token")
    body = await request.json()
    d_str = str(body.get("date") or db.today_str()).strip()
    t_str = str(body.get("time") or "18:00").strip()
    sender = str(body.get("sender_name") or "친구").strip() or "친구"
    title = str(body.get("title") or "약속").strip() or "약속"
    uid = info.get("user_id")
    ctx_tok = db.set_current_user_id(uid)
    try:
        db.save_chat_message(
            role="assistant",
            content=f"공유 시간표에서 **{sender}**님이 **{d_str} {t_str} ({title})** 약속을 제안했어요! 시간표에 추가할까요?",
        )
        events.publish("decision", get_app_state(), user_id=uid)
    finally:
        db.reset_current_user_id(ctx_tok)
    return {"ok": True}
