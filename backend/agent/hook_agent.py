"""Event-hook agent: live Deep Agents interpretation with deterministic fallback."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from backend import adherence, db
from backend.agent import judgments
from backend.agent.deep_agent import (
    _enforce_naver_place_decision,
    _persist_and_trace_decision,
    _refresh_sim_travel,
)
from backend.agent.llm import is_live_llm_configured
from backend.agent.prompts import HOOK_SYSTEM_PROMPT
from backend.agent.tools import HOOK_TOOLS
from backend.agent_core.llm_runner import invoke_live_agent, latest_tool_output
from backend.config import settings


def _signature_map(blocks: list[dict[str, Any]]) -> dict[str, tuple[Any, ...]]:
    fields = (
        "date",
        "title",
        "start_time",
        "end_time",
        "flexibility",
        "location_name",
        "status",
        "related_room",
    )
    return {
        str(b.get("id")): tuple(b.get(field) for field in fields)
        for b in blocks
        if b.get("id")
    }


def _has_schedule_change(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> bool:
    return _signature_map(before) != _signature_map(after)


def _synthetic_notification(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(event.get("id") or ""),
        "package_name": "pulseroute.hook",
        "room_title": "hook",
        "sender": str(event.get("event_type") or "hook"),
        "text": json.dumps(event.get("payload") or {}, ensure_ascii=False)[:1200],
        "timestamp": str(event.get("created_at") or db.now_iso()),
    }


def _persist_payload(
    event: dict[str, Any],
    payload: dict[str, Any],
    tool_calls: list[dict[str, Any]],
    metadata: dict[str, Any],
) -> dict[str, Any]:
    profile = db.get_active_profile() or {}
    return _persist_and_trace_decision(
        _synthetic_notification(event),
        profile,
        tool_calls,
        payload,
        metadata=metadata,
    )


def _run_live_hook_agent(
    event: dict[str, Any],
    deterministic: dict[str, Any],
    *,
    judgment: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    det_hint = {
        k: v
        for k, v in deterministic.items()
        if k not in {"before_blocks", "after_blocks"}
    }
    prompt = (
        "아래 이벤트 훅을 처리하라. 필요한 도구를 호출한 뒤 최종 JSON 결정만 반환하라.\n"
        + json.dumps(
            {
                "event": {
                    "id": event.get("id"),
                    "event_type": event.get("event_type"),
                    "source": event.get("source"),
                    "payload": event.get("payload") or {},
                    "created_at": event.get("created_at"),
                },
                "deterministic_candidate": det_hint,
                "decision_model_judgment": judgment,
            },
            ensure_ascii=False,
        )
    )
    result = invoke_live_agent(
        system_prompt=HOOK_SYSTEM_PROMPT,
        user_prompt=prompt,
        tools=HOOK_TOOLS,
        timeout_seconds=settings.HOOK_AGENT_TIMEOUT_SECONDS,
    )
    if result.parsed is None or not result.decision_type:
        return None
    parsed = result.parsed
    decision_type = result.decision_type
    tool_calls = result.tool_calls

    if decision_type == "ACTION_PROPOSED":
        sim_out = latest_tool_output(tool_calls, "simulate_reschedule")
        if isinstance(sim_out, dict):
            if not parsed.get("before_blocks"):
                parsed["before_blocks"] = sim_out.get("before_blocks", [])
            if not parsed.get("after_blocks"):
                parsed["after_blocks"] = sim_out.get("after_blocks", [])
            if not parsed.get("diff_summary"):
                parsed["diff_summary"] = sim_out.get("diff_summary", "")
        if not parsed.get("after_blocks") and deterministic.get("decision_type") == "ACTION_PROPOSED":
            parsed["before_blocks"] = deterministic.get("before_blocks", [])
            parsed["after_blocks"] = deterministic.get("after_blocks", [])
            if not parsed.get("diff_summary"):
                parsed["diff_summary"] = deterministic.get("diff_summary", "")
        if not parsed.get("after_blocks"):
            return None
        before_for_refresh = parsed.get("before_blocks") or db.get_schedule()
        if not parsed.get("before_blocks"):
            parsed["before_blocks"] = before_for_refresh
        profile = db.get_active_profile() or {}
        refreshed = _refresh_sim_travel(
            {
                "after_blocks": parsed["after_blocks"],
                "diff_summary": parsed.get("diff_summary", ""),
            },
            profile,
        )
        parsed["after_blocks"] = refreshed.get("after_blocks") or parsed["after_blocks"]
        if refreshed.get("diff_summary"):
            parsed["diff_summary"] = refreshed["diff_summary"]
        place_ok, _bad_place = _enforce_naver_place_decision(
            parsed, parsed.get("before_blocks") or []
        )
        if not place_ok:
            before = parsed.get("before_blocks") or db.get_schedule()
            parsed = {
                "decision_type": "HOLD",
                "confidence": 0.9,
                "reason": "훅 제안 장소가 네이버 지도에서 확인되지 않아 일정 변경을 보류함",
                "evidence": ["네이버 지도에 실제로 등록된 장소만 일정에 사용할 수 있음"],
                "diff_summary": "네이버 지도에서 실제 장소 확인 대기",
                "reply_draft": (
                    "네이버 지도에서 확인되지 않는 장소는 일정에 넣을 수 없어요. "
                    "실제로 있는 장소 이름을 알려주시면 반영해 드릴게요!"
                ),
                "before_blocks": before,
                "after_blocks": before,
                "route_info": None,
                "requires_approval": False,
                "approval_status": "N/A",
            }
            parsed["_tool_calls"] = tool_calls
            return parsed
        if not _has_schedule_change(parsed.get("before_blocks") or [], parsed["after_blocks"]):
            parsed["decision_type"] = "NO_CHANGE"
            parsed["diff_summary"] = "변경 사항 없음"
            parsed["requires_approval"] = False
            parsed["approval_status"] = "N/A"
            return parsed

    route_out = latest_tool_output(tool_calls, "calculate_naver_route")
    if not parsed.get("route_info") and isinstance(route_out, dict):
        parsed["route_info"] = route_out
    parsed["requires_approval"] = decision_type == "ACTION_PROPOSED"
    parsed["approval_status"] = "PENDING" if decision_type == "ACTION_PROPOSED" else "N/A"
    parsed["_tool_calls"] = tool_calls
    return parsed


def run_hook_agent(event: dict[str, Any]) -> dict[str, Any]:
    """Run one hook event and persist the resulting decision (PENDING for changes)."""
    from backend import automation

    event_type = str(event.get("event_type") or "")
    deterministic = automation.deterministic_hook_candidate(event)
    schedule_blocks = db.get_schedule()
    location = db.get_device_location()
    now_iso = db.now_iso()
    judgment: dict[str, Any] | None = None
    ended_judgment: dict[str, Any] | None = None
    if event_type == "time.event_ended":
        payload = event.get("payload") or {}
        target_id = str(payload.get("event_id") or payload.get("block_id") or "")
        target = next(
            (b for b in schedule_blocks if str(b.get("id")) == target_id), None
        )
        finding: dict[str, Any] = {}
        if target:
            try:
                now_dt = datetime.fromisoformat(now_iso[:19])
            except ValueError:
                now_dt = datetime.now()
            location = location or {}
            fresh = adherence.is_location_fresh(location, now_dt)
            distance_m: float | None = None
            try:
                if (
                    target.get("lat") is not None
                    and target.get("lng") is not None
                    and location.get("lat") is not None
                    and location.get("lng") is not None
                    and not (float(target["lat"]) == 0.0 and float(target["lng"]) == 0.0)
                ):
                    distance_m = adherence.haversine_m(
                        float(target["lat"]),
                        float(target["lng"]),
                        float(location["lat"]),
                        float(location["lng"]),
                    )
            except (TypeError, ValueError):
                distance_m = None
            at_destination = (
                distance_m <= adherence.ARRIVAL_RADIUS_M
                if distance_m is not None
                else adherence.is_at_destination(target, location)
            )
            status = "UNKNOWN"
            try:
                start_dt = datetime.fromisoformat(str(target.get("start_time") or "")[:19])
                end_dt = datetime.fromisoformat(str(target.get("end_time") or "")[:19])
                if fresh:
                    if at_destination:
                        status = "ATTENDED"
                    elif now_dt >= end_dt:
                        status = "MISSED"
                    elif now_dt >= start_dt:
                        status = "ONGOING"
                    else:
                        status = "BEFORE"
                else:
                    status = "STALE_LOCATION"
            except ValueError:
                if not fresh:
                    status = "STALE_LOCATION"
            finding = {
                "status": status,
                "phase": "ended",
                "at_destination": at_destination,
                "location_fresh": fresh,
                "distance_m": round(distance_m) if distance_m is not None else None,
            }
        ended_judgment = judgments.judge_event_ended(
            event,
            target_block=target,
            location=location,
            deterministic_candidate=deterministic,
            finding=finding,
            now=now_iso,
        )
    else:
        judgment = judgments.judge_hook_event(
            event_type,
            event,
            deterministic,
            schedule=schedule_blocks,
            location=location,
            now=now_iso,
        )
    live: dict[str, Any] | None = None

    if is_live_llm_configured() and event_type not in {"time.event_ended"}:
        try:
            live = _run_live_hook_agent(event, deterministic, judgment=judgment)
        except Exception:
            live = None

    chosen: dict[str, Any]
    tool_calls: list[dict[str, Any]] = []
    runner = "deterministic_hook"
    det_actionable = deterministic.get("decision_type") == "ACTION_PROPOSED"
    if live is not None:
        live_tool_calls = live.pop("_tool_calls", [])
        if live.get("decision_type") == "ACTION_PROPOSED":
            chosen = live
            tool_calls = live_tool_calls
            runner = "hook_deepagents_live"
        elif det_actionable and event_type not in {"external.hook"}:
            # Time/location hooks must not be missed when the live agent answers NO_CHANGE.
            chosen = deterministic
        else:
            chosen = live
            tool_calls = live_tool_calls
            runner = "hook_deepagents_live"
    else:
        chosen = deterministic

    if (
        event_type == "time.event_ended"
        and ended_judgment
        and chosen.get("decision_type") == "ACTION_PROPOSED"
        and ended_judgment.get("attendance") == "MISSED"
        and float(ended_judgment.get("attendance_probability") or 0.0) >= 0.75
    ):
        blocked = chosen.get("before_blocks") or schedule_blocks
        chosen = {
            **chosen,
            "decision_type": "HOLD",
            "requires_approval": False,
            "approval_status": "N/A",
            "reason": "판단 모델이 일정 미참석 가능성을 감지해 확인이 필요함",
            "evidence": [
                *(chosen.get("evidence") or []),
                (
                    f"판단 모델({ended_judgment.get('model') or 'decider-4b'}): "
                    f"미참석 확률 {ended_judgment.get('attendance_probability')}"
                ),
            ],
            "reply_draft": (
                "약속 시간이 지났는데 아직 도착 기록이 확인되지 않아요. "
                "참석했는지 알려주시면 일정을 정리해 드릴게요!"
            ),
            "before_blocks": blocked,
            "after_blocks": blocked,
        }
    chosen.setdefault("requires_approval", chosen.get("decision_type") == "ACTION_PROPOSED")
    chosen.setdefault(
        "approval_status", "PENDING" if chosen.get("decision_type") == "ACTION_PROPOSED" else "N/A"
    )
    metadata: dict[str, Any] = {
        "runner": runner,
        "event_id": event.get("id"),
        "event_type": event_type,
    }
    active_judgment = ended_judgment or judgment
    if isinstance(active_judgment, dict):
        metadata["decision_model"] = {
            "model": active_judgment.get("model"),
            "action": active_judgment.get("action"),
            "risk": active_judgment.get("risk"),
            "attendance": active_judgment.get("attendance"),
        }
    return _persist_payload(event, chosen, tool_calls, metadata=metadata)
