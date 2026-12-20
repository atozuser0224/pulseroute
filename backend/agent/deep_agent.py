"""LangChain Deep Agents runner with deterministic tool-calling fallback."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, AsyncIterator

from deepagents import create_deep_agent

from backend import db, people_graph, phone_use, room_memory, routing, scheduler, tracer
from backend.agent import (
    appointment_nlu,
    decision_model,
    input_mode,
    judgments,
    memory as user_memory,
    message_ai,
    onboarding,
    place_ai,
)
from backend.agent.llm import get_llm, is_live_llm_configured
from backend.agent_core.events import trigger_kind
from backend.agent_core.intervention import apply_feedback_guard
from backend.agent_core.llm_runner import (
    LIVE_DECISION_TYPES as _LIVE_DECISION_TYPES,
    collect_live_tool_calls as _collect_live_tool_calls,
    extract_json_block as _extract_json_block,
    invoke_live_agent,
    latest_tool_output as _latest_tool_output,
    normalize_live_decision_type as _normalize_live_decision_type,
)
from backend.agent.prompts import NOTIFICATION_SYSTEM_PROMPT, PI_CHAT_SYSTEM_PROMPT
from backend.agent.tools import (
    ALL_TOOLS,
    NOTIFICATION_TOOLS,
    calculate_naver_route,
    get_action_history,
    get_conversation_history,
    get_current_schedule,
    get_user_profile,
    propose_schedule_patch,
    simulate_reschedule,
)
from backend.config import settings


def _invoke_tool(
    tool_obj: Any,
    args: dict[str, Any],
    tool_calls: list[dict[str, Any]],
) -> Any:
    """Invoke a LangChain @tool and record timing + structured arguments."""
    t0 = time.perf_counter()
    output = tool_obj.invoke(args)
    duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
    tool_calls.append(
        {
            "tool": tool_obj.name,
            "input": args,
            "output": output,
            "duration_ms": duration_ms,
        }
    )
    return output


def _build_deep_agent(
    system_prompt: str,
    streaming: bool = False,
    tools: list[Any] | None = None,
) -> Any:
    """Construct the LangChain Deep Agent compiled graph."""
    return create_deep_agent(
        model=get_llm(streaming=streaming),
        tools=tools if tools is not None else ALL_TOOLS,
        system_prompt=system_prompt,
    )


_APPOINTMENT_CONTEXT_CUES = (
    "약속",
    "만나",
    "보자",
    "볼까",
    "늦게",
    "늦어",
    "도착",
    "갈거",
    "갈 것",
    "출발",
    "기다리",
    "책읽",
    "와서",
    "먼저가",
)


def _room_appointment_context(
    conv_res: dict[str, Any],
    current_notification_id: str = "",
    base_date: str = "",
    reference_time: str = "",
) -> dict[str, Any]:
    """Collect partial appointment fields from recent same-room messages.

    The conversation history comes back newest-first from SQLite; replay it in
    chronological order so the latest mention of each field wins. A 24-hour
    window keeps stale topics from leaking into new requests.
    """
    result: dict[str, Any] = {
        "place": None,
        "date": None,
        "time": None,
        "meridiem": "",
        "has_cue": False,
        "has_reschedule": False,
        "has_time": False,
        "has_place": False,
        "has_date": False,
        "messages": [],
    }
    ref_dt: datetime | None = None
    if reference_time:
        try:
            ref_dt = datetime.fromisoformat(str(reference_time)[:19])
        except ValueError:
            ref_dt = None

    items = [
        item
        for item in (conv_res.get("notifications") or [])
        if not (
            current_notification_id
            and str(item.get("id") or "") == str(current_notification_id)
        )
    ]
    items.sort(key=lambda item: str(item.get("timestamp") or ""))

    for item in items:
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        timestamp = str(item.get("timestamp") or "")
        if ref_dt and timestamp:
            try:
                item_dt = datetime.fromisoformat(timestamp[:19])
            except ValueError:
                item_dt = None
            if item_dt and abs((ref_dt - item_dt).total_seconds()) > 24 * 3600:
                continue
        msg_base = (timestamp[:10] if timestamp else "") or base_date or db.today_str()
        parsed_date = appointment_nlu.parse_date(text, msg_base)
        if parsed_date and base_date and parsed_date < str(base_date)[:10]:
            parsed_date = None
        time_info = appointment_nlu.parse_time(
            text,
            parsed_date or msg_base,
            reference_time=timestamp or reference_time or None,
        )
        place = appointment_nlu.extract_place(text)
        meridiem = time_info.get("meridiem_hint") or appointment_nlu.extract_meridiem(text)
        normalized = appointment_nlu.normalize_korean_hours(text)
        cue = bool(
            appointment_nlu.has_appointment_cue(text)
            or appointment_nlu.has_reschedule_cue(text)
            or any(c in normalized for c in _APPOINTMENT_CONTEXT_CUES)
        )
        reschedule = bool(
            appointment_nlu.has_reschedule_cue(text)
            or any(k in normalized for k in appointment_nlu.RESCHEDULE_MARKERS)
        )
        if place:
            result["place"] = place
            result["has_place"] = True
            # A venue mention in a 1:1 chat is itself useful appointment context.
            cue = True
        if parsed_date:
            result["date"] = parsed_date
            result["has_date"] = True
        if time_info.get("has_time"):
            result["time"] = time_info
            result["has_time"] = True
        if meridiem:
            result["meridiem"] = meridiem
        if cue:
            result["has_cue"] = True
        if reschedule:
            result["has_reschedule"] = True
        result["messages"].append(
            {
                "id": item.get("id", ""),
                "timestamp": timestamp,
                "text": text,
                "place": place,
                "date": parsed_date,
                "time": time_info if time_info.get("has_time") else None,
                "cue": cue,
            }
        )
    return result


def _notification_place_bias() -> tuple[float, float] | None:
    """Prefer the live user location, then the active campus, when ranking NAVER Map places."""
    loc = db.get_device_location()
    if isinstance(loc, dict) and loc.get("lat") is not None and loc.get("lng") is not None:
        try:
            return (float(loc["lat"]), float(loc["lng"]))
        except (TypeError, ValueError):
            pass
    return routing.get_location_coord("대학 캠퍼스")


def _resolve_place(
    place_name: str,
    search_query: str | None = None,
) -> dict[str, Any] | None:
    """Resolve a place with the live location bias and optional AI NAVER query."""
    kwargs: dict[str, Any] = {"near": _notification_place_bias()}
    query = str(search_query or "").strip()
    if query:
        kwargs["search_query"] = query
    return routing.resolve_naver_place(place_name, **kwargs)


_AMPM_MARKERS = ("오전", "새벽", "아침")
_PM_MARKERS = ("오후", "저녁", "밤", "이따", "퇴근", "야근")
_TIME_CHANGE_WORDS = (
    "미뤄",
    "미룰",
    "바꿔",
    "바꿀",
    "변경",
    "옮겨",
    "옮길",
    "당겨",
    "늦춰",
    "앞당",
)


def _select_time_match(
    text: str, matches: list[re.Match[str]]
) -> re.Match[str] | None:
    """Pick the *new* time in a reschedule sentence instead of the original one.

    Examples:
      "오늘 저녁 7시 약속 8시로 미뤄줘" -> match "8시"
      "7시 말고 8시에 보자" -> match "8시" (after the correction marker)
      "7시에 보자" -> match "7시"
    """
    if not matches:
        return None
    corrections = list(
        re.finditer(r"(?:말고|대신|아니라|아니고)", text)
    )
    if corrections:
        after = [m for m in matches if m.start() >= corrections[-1].end()]
        if after:
            return after[-1]
    for match in reversed(matches):
        tail = text[match.end() : match.end() + 8]
        if re.match(r"\s*(?:로|으로)(?:\s|$|[.,!?~])", tail):
            return match
    if len(matches) > 1 and any(word in text for word in _TIME_CHANGE_WORDS):
        return matches[-1]
    if len(matches) > 1 and "약속" in text:
        return matches[-1]
    return matches[0]


_TIME_EXPR_RE = re.compile(
    r"(오전|오후|새벽|아침|점심|저녁|밤)?\s*(\d{1,2})\s*(?::|시)\s*(반|\d{1,2})?"
)


def _find_ambiguous_hour(text: str) -> int | None:
    """Return bare hour (1..11) when meridiem (오전/오후/새벽/아침/저녁/밤) is omitted."""
    normalized = appointment_nlu.normalize_korean_hours(text)
    matches = list(_TIME_EXPR_RE.finditer(normalized))
    match = _select_time_match(normalized, matches)
    if not match:
        return None
    prefix = normalized[max(0, match.start() - 6) : match.end()]
    if any(k in prefix for k in (*_AMPM_MARKERS, *_PM_MARKERS)):
        return None
    if any(k in normalized for k in ("오전", "오후", "새벽", "아침", "저녁", "밤", "이따", "퇴근", "야근")):
        return None
    h = int(match.group(2))
    if 1 <= h <= 11:
        return h
    return None


def _resolve_ambiguous_hour(
    amb_hour: int,
    target_block: dict[str, Any] | None,
    conv_res: dict[str, Any],
    base_date: str | None = None,
    reference_time: str | None = None,
) -> int | None:
    """Resolve a bare 1..11 hour using target time, room context, or afternoon clock.

    Returns the resolved 24-hour value (e.g. 19 for '7시'), or None when context
    does not disambiguate and the agent must ask a HOLD question.
    """
    if target_block:
        raw = str(target_block.get("start_time") or "")
        if len(raw) >= 13 and raw[11:13].isdigit():
            target_hour = int(raw[11:13])
            if target_hour == amb_hour or target_hour == amb_hour + 12:
                return target_hour
    for item in conv_res.get("notifications") or []:
        text = appointment_nlu.normalize_korean_hours(str(item.get("text") or ""))
        if not re.search(rf"(?<!\d){amb_hour}\s*(?:시|:)", text):
            continue
        if any(k in text for k in ("저녁", "오후", "밤")):
            return amb_hour + 12
        if any(k in text for k in ("오전", "아침", "새벽")):
            return amb_hour
    # Same-day afternoon/evening messages like "한 여섯시?" / "여섯시쯤?" mean 18:00.
    if base_date and reference_time and 5 <= amb_hour <= 11:
        try:
            ref_dt = datetime.fromisoformat(str(reference_time)[:19])
        except ValueError:
            ref_dt = None
        if ref_dt and ref_dt.date().isoformat() == str(base_date)[:10] and ref_dt.hour >= 12:
            return amb_hour + 12
    return None


def _parse_hhmm_from_text(text: str, default_dt: str) -> tuple[str, str]:
    """Extract the target HH:MM time expression (e.g. '7시', '19:30', '8시로') if present."""
    base_date = default_dt[:10]
    normalized = appointment_nlu.normalize_korean_hours(text)
    matches = list(_TIME_EXPR_RE.finditer(normalized))
    match = _select_time_match(normalized, matches)
    if not match:
        return default_dt, ""
    ampm, hour_str, min_str = match.group(1), match.group(2), match.group(3)
    hour = int(hour_str)
    minute = 30 if min_str == "반" else (int(min_str) if min_str else 0)
    prefix = normalized[max(0, match.start() - 6) : match.start()]
    if ampm in ("오후", "저녁", "밤") and hour < 12:
        hour += 12
    elif ampm in ("오전", "새벽", "아침"):
        if ampm == "새벽" and hour == 12:
            hour = 0
    elif ampm is None:
        if any(k in prefix for k in _AMPM_MARKERS) or any(k in normalized for k in ("새벽", "아침", "오전")):
            pass
        elif 1 <= hour <= 6:
            # In Korean scheduling, bare 1시~6시 defaults to afternoon (13:00~18:00)
            hour += 12
        elif 7 <= hour <= 11 and any(k in normalized for k in ("저녁", "밤", "이따", "퇴근", "야근")):
            hour += 12
    return f"{base_date}T{hour:02d}:{minute:02d}:00", ""


_DELAY_CUE_WORDS = ("늦", "지연", "미뤄", "미룰", "지각", "도착")


def _parse_delay_minutes(text: str) -> int | None:
    """Return minutes from phrases like '10분만 늦어' or '15분 정도 늦을 것 같아'."""
    normalized = appointment_nlu.normalize_korean_hours(text)
    if not any(word in normalized for word in _DELAY_CUE_WORDS):
        return None
    match = re.search(
        r"(\d{1,3})\s*분(?:\s*(?:만|정도|쯤|더|일찍|일찍이))?", normalized
    )
    if not match:
        return None
    minutes = int(match.group(1))
    if 0 < minutes <= 240:
        return minutes
    return None


# Backward-compatible helper for tests/callers that still pass a match-like object.
class _DelayInfo:
    def __init__(self, minutes: int) -> None:
        self._minutes = minutes

    def group(self, index: int) -> str:
        return str(self._minutes) if index == 1 else ""


def _delay_match_from_text(text: str) -> _DelayInfo | None:
    minutes = _parse_delay_minutes(text)
    return _DelayInfo(minutes) if minutes is not None else None


def _pick_target_block(
    blocks: list[dict[str, Any]],
    notification: dict[str, Any],
) -> dict[str, Any] | None:
    room = notification.get("room_title", "")
    sender = notification.get("sender", "")
    text = notification.get("text", "")

    for blk in blocks:
        if blk.get("flexibility") == "TRAVEL":
            continue
        rel = blk.get("related_room", "")
        if rel and (rel in (room, sender) or rel in text):
            return blk

    candidates = [
        blk
        for blk in blocks
        if blk.get("flexibility") != "TRAVEL"
        and str(blk.get("status") or "") != "CANCELED"
    ]
    if not candidates:
        return None
    base_date = appointment_nlu.resolve_base_date(notification, db.today_str())
    parsed_date = appointment_nlu.parse_date(text, base_date)
    parsed_time = appointment_nlu.parse_time(text, parsed_date or base_date)
    text_loc = appointment_nlu.extract_place(text) or routing.resolve_location_name(text)
    best: tuple[int, dict[str, Any]] | None = None
    for blk in candidates:
        score = 0
        block_date = str(blk.get("date") or "")
        block_hm = str(blk.get("start_time") or "")[11:16]
        if parsed_date and block_date == parsed_date:
            score += 1
        if parsed_time.get("start"):
            start_text = str(parsed_time["start"])
            if start_text[:10] == block_date and start_text[11:16] == block_hm:
                score += 4
        elif parsed_time.get("ambiguous_hour") is not None and block_hm:
            hour = int(parsed_time["ambiguous_hour"])
            minute = int(parsed_time.get("raw_minute") or 0)
            if block_hm in (
                f"{hour:02d}:{minute:02d}",
                f"{(hour + 12) % 24:02d}:{minute:02d}",
            ):
                score += 3
        if text_loc:
            block_loc = str(blk.get("location_name") or "")
            resolved_text = routing.resolve_location_name(text_loc)
            resolved_block = routing.resolve_location_name(block_loc)
            if (
                text_loc in block_loc
                or block_loc in text_loc
                or (resolved_text and resolved_text == resolved_block)
            ):
                score += 3
        title = str(blk.get("title") or "")
        if any(token and len(token) >= 2 and token in text for token in title.split()):
            score += 1
        if score >= 3 and (best is None or score > best[0]):
            best = (score, blk)
    if best is not None:
        return best[1]
    if len(candidates) == 1:
        return candidates[0]
    return None


def _find_prev_location(blocks: list[dict[str, Any]], target_id: str, target_start: str) -> str:
    prevs = [
        b
        for b in blocks
        if b.get("id") != target_id
        and b.get("flexibility") != "TRAVEL"
        and b.get("start_time", "") < target_start
    ]
    if not prevs:
        return "대학 캠퍼스"
    prevs.sort(key=lambda b: b.get("end_time", ""))
    return str(prevs[-1].get("location_name") or "대학 캠퍼스")


def _format_reply_draft(
    sender: str,
    tone: str,
    new_location: str,
    prev_location: str,
    route: dict[str, Any],
    sim: dict[str, Any],
    prev_end_hhmm: str,
    new_location_detail: str = "",
) -> str:
    mode_label = "택시" if route["mode"] == "TAXI" else "대중교통"
    dur = route["duration_minutes"]
    adj_start = sim["adjusted_start"][11:16]
    delay = sim.get("delay_minutes", 0)
    loc_text = new_location_detail or new_location

    if delay > 0:
        if tone == "polite":
            return (
                f"{sender}님, {prev_location} 일정이 {prev_end_hhmm}에 끝나서 "
                f"{mode_label}로 {loc_text}까지 약 {dur}분 걸립니다. "
                f"여유 시간 포함해 {adj_start}쯤 도착 가능한데 괜찮으실까요?"
            )
        return (
            f"{sender}야, {prev_location} 미팅이 {prev_end_hhmm}에 끝나서 "
            f"{mode_label} 타면 {loc_text}까지 {dur}분 걸려! "
            f"이동 여유까지 잡으면 {adj_start}에 도착할 수 있을 것 같은데 괜찮아?"
        )

    if tone == "polite":
        return (
            f"{sender}님, {prev_location}에서 {mode_label}로 {loc_text}까지 "
            f"약 {dur}분 소요되어 요청하신 {adj_start} 정시에 도착 가능합니다. 그때 뵙겠습니다!"
        )
    return (
        f"{sender}야, {prev_location}에서 {mode_label} 타면 {loc_text}까지 "
        f"{dur}분이라 {adj_start} 정시에 딱 맞춰서 갈 수 있어! 그때 보자."
    )


def _apply_meridiem_to_time_info(
    time_info: dict[str, Any] | None,
    meridiem: str,
    base_date: str,
) -> dict[str, Any] | None:
    """Apply an explicit AM/PM hint to an ambiguous parsed time."""
    if not time_info or time_info.get("ambiguous_hour") is None:
        return time_info
    mode = str(meridiem or time_info.get("meridiem") or "").upper()
    if mode not in {"AM", "PM"}:
        return time_info
    ambiguous = int(time_info["ambiguous_hour"])
    if mode == "PM":
        hour = ambiguous + 12 if ambiguous < 12 else ambiguous
    else:
        hour = 0 if ambiguous == 12 else ambiguous
    start, end = appointment_nlu.resolve_ambiguous_time(time_info, base_date, hour)
    resolved = dict(time_info)
    resolved["ambiguous_hour"] = None
    resolved["start"] = start
    resolved["end"] = end
    resolved["hour"] = hour
    resolved["meridiem"] = mode
    return resolved


def _rebase_time_info_date(
    time_info: dict[str, Any] | None,
    new_date: str,
) -> dict[str, Any] | None:
    """Move an absolute parsed start/end onto the context-resolved date."""
    if not time_info or time_info.get("relative") or not time_info.get("start"):
        return time_info
    new_day = str(new_date or "")[:10]
    old_start_text = str(time_info.get("start") or "")
    if not new_day or old_start_text[:10] == new_day:
        return time_info
    try:
        old_start = datetime.fromisoformat(old_start_text)
        new_start = datetime.fromisoformat(f"{new_day}{old_start_text[10:]}")
        delta = None
        if time_info.get("end"):
            old_end = datetime.fromisoformat(str(time_info["end"]))
            delta = old_end - old_start
    except ValueError:
        return time_info
    copy = dict(time_info)
    copy["start"] = new_start.strftime("%Y-%m-%dT%H:%M:%S")
    if delta is not None:
        copy["end"] = (new_start + delta).strftime("%Y-%m-%dT%H:%M:%S")
    return copy


_VOCATIVE_RE = re.compile(
    r"(?:^|[,!?~]\s*)([가-힣]{1,4})(?:야|아)(?=[\s,!.?~]|$)"
)
_VOCATIVE_STOP_WORDS = {"와", "아", "야", "이", "그", "저", "너", "나", "우리", "내", "진짜", "엥", "아니"}


def _addressed_other_person(text: str, user_name: str = "") -> str:
    """Return a vocative name when a group message calls someone other than the user."""
    for match in _VOCATIVE_RE.finditer(str(text or "")):
        candidate = match.group(1).strip()
        if not candidate or candidate in _VOCATIVE_STOP_WORDS:
            continue
        if user_name and candidate == user_name:
            continue
        return candidate
    return ""


def _ai_time_info(ai_analysis: dict[str, Any]) -> dict[str, Any]:
    """Convert message_ai start/end fields into the time_info dict used by flows."""
    date = str(ai_analysis.get("date") or "").strip()
    start = str(ai_analysis.get("start_time") or "").strip()
    end = str(ai_analysis.get("end_time") or "").strip()
    ambiguous = ai_analysis.get("ambiguous_hour")
    meridiem = str(ai_analysis.get("meridiem") or "").strip().upper()
    has_time = bool(start or ambiguous is not None)
    return {
        "has_time": has_time,
        "start": f"{date}T{start}:00" if (date and start) else None,
        "end": f"{date}T{end}:00" if (date and end) else None,
        "start_time": start,
        "end_time": end,
        "ambiguous_hour": ambiguous,
        "raw_minute": 0,
        "meridiem": meridiem if ambiguous is not None else "",
    }


def _ai_classify_notification(
    ai_analysis: dict[str, Any],
    notification: dict[str, Any],
    blocks: list[dict[str, Any]],
    conv_res: dict[str, Any],
    judgment: dict[str, Any] | None,
) -> tuple[str, dict[str, Any]] | None:
    """Map model semantic analysis onto notification/chat decision kinds."""
    intent = str(ai_analysis.get("intent") or "")
    meta = {
        "decision_model": judgment,
        "message_ai": ai_analysis,
    }
    if not bool(ai_analysis.get("directed_to_user", True)):
        return "SILENT", {
            **meta,
            "reason": "메시지 AI 분석: 사용자에게 향한 약속/요청이 아님",
        }
    if intent in {"CHATTER", "NOISE", "ACTION_REQUEST"}:
        return "SILENT", {
            **meta,
            "reason": f"메시지 AI 분석: 일정 약속이 아닌 {intent or '대화'}",
        }
    target_block: dict[str, Any] | None = None
    target_id = str(ai_analysis.get("target_block_id") or "").strip()
    if target_id:
        target_block = next(
            (block for block in blocks if str(block.get("id") or "") == target_id),
            None,
        )
    place = str(ai_analysis.get("place") or "").strip()
    place_query = str(ai_analysis.get("naver_query") or "").strip()
    if intent == "CANCEL_APPOINTMENT":
        if target_block is not None:
            return "CANCEL", {"target_block": target_block, **meta}
        return "HOLD", {
            **meta,
            "reason": "메시지 AI 분석: 취소 요청이지만 대상 약속을 찾지 못함",
            "hold_draft": "어떤 약속을 취소하는지 찾지 못했어요. 일정 이름이나 시간을 알려주시면 바로 정리해 드릴게요!",
        }
    if intent == "CONFIRM_EXISTING":
        if target_block is not None:
            return "NO_CHANGE", {
                "target_block": target_block,
                "reason": "메시지 AI 분석: 이미 잡힌 약속에 대한 확인 메시지",
                **meta,
            }
        return "SILENT", {**meta, "reason": "메시지 AI 분석: 확인할 기존 약속 없음"}
    if intent == "NEW_APPOINTMENT":
        time_info = _ai_time_info(ai_analysis)
        ai_date = str(ai_analysis.get("date") or "").strip() or None
        if (
            not ai_date
            and not time_info.get("has_time")
            and not place
            and not place_query
            and float(ai_analysis.get("confidence") or 0.0) < 0.8
        ):
            return "SILENT", {
                **meta,
                "reason": "메시지 AI 분석: 구체적인 날짜·시간·장소가 없는 막연한 제안",
            }
        return "NEW_APPOINTMENT", {
            "date": ai_date,
            "base_date": db.today_str(),
            "time": time_info,
            "place": place or place_query or None,
            "place_query": place_query,
            "duration_minutes": ai_analysis.get("duration_minutes"),
            "recurrence": ai_analysis.get("recurrence"),
            "context_used": ["message_ai"],
            "context_messages": len(conv_res.get("notifications") or []),
            **meta,
        }
    if intent == "UPDATE_APPOINTMENT":
        if target_block is None:
            return "HOLD", {
                **meta,
                "reason": "메시지 AI 분석: 변경할 기존 약속을 특정하지 못함",
                "hold_draft": "어떤 약속을 바꿀지 알려주시면 바로 조정해 드릴게요!",
            }
        return "ACTION_PROPOSED", {
            "target_block": target_block,
            "resolved_loc": place_query or place or None,
            "place_query": place_query,
            "ai_time": _ai_time_info(ai_analysis),
            "delay_match": None,
            "delay_minutes": ai_analysis.get("delay_minutes"),
            **meta,
        }
    return None


def _classify_notification(
    notification: dict[str, Any],
    blocks: list[dict[str, Any]],
    conv_res: dict[str, Any] | None = None,
    *,
    judgment: dict[str, Any] | None = None,
    allow_model: bool = True,
    ai_analysis: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    conv_res = conv_res or {}
    text = str(notification.get("text", "")).strip()
    room = str(notification.get("room_title", "")).strip()
    sender = str(notification.get("sender", "")).strip()
    current_id = str(notification.get("id") or "")
    base_date = appointment_nlu.resolve_base_date(notification, db.today_str())
    reference_time = str(notification.get("timestamp") or db.now_iso())
    relationship = conv_res.get("relationship") if isinstance(conv_res, dict) else None
    is_group = appointment_nlu.is_group_chat(room, sender) or bool(
        isinstance(relationship, dict) and relationship.get("is_group")
    )

    if judgment is None and allow_model:
        recent_rows = conv_res.get("notifications") if isinstance(conv_res, dict) else None
        judgment = judgments.judge_notification(
            notification,
            recent_messages=list(recent_rows or []),
            schedule=blocks,
            relationship=relationship if isinstance(relationship, dict) else None,
            today=base_date,
            now=reference_time,
        )
    model_silent = judgments.is_silent_intent(judgment)
    model_plan = judgments.is_plan_intent(judgment)
    model_intent = str((judgment or {}).get("intent") or "")

    # 1. Group messages addressed to another participant are never for the user.
    if is_group:
        try:
            user_name = str((db.get_active_profile() or {}).get("name") or "").strip()
        except Exception:
            user_name = ""
        other_person = _addressed_other_person(text, user_name)
        if other_person and other_person not in {sender, room}:
            return "SILENT", {
                "reason": f"단톡방에서 다른 사람('{other_person}')에게 향한 대화로 사용자 일정과 무관함",
                "decision_model": judgment,
            }

    # 2. Target block + venue/time expressions
    target_block = _pick_target_block(blocks, notification)
    explicit_place = appointment_nlu.extract_place(text)
    resolved_loc = explicit_place or routing.resolve_location_name(text)
    target_related = False
    if target_block is not None:
        related_room = str(target_block.get("related_room") or "")
        target_related = bool(
            related_room
            and (related_room in (room, sender) or related_room in text)
        )

    # Strong cancel requests must survive a model that mislabels the message as
    # noise; when the target cannot be linked to the sender, ask which plan.
    strong_cancel_cues = ("취소", "미루자", "못 볼 것 같", "못 만날 것 같", "안 갈래", "못 가")
    has_cancel_cue = any(k in text for k in strong_cancel_cues)
    rel_type = str((relationship or {}).get("type") or "") if isinstance(relationship, dict) else ""
    if rel_type != "service" and (model_intent == "CANCEL_APPOINTMENT" or has_cancel_cue):
        if target_block is not None and target_related:
            return "CANCEL", {
                "target_block": target_block,
                "decision_model": judgment,
            }
        return "HOLD", {
            "reason": (
                "일정 취소 의도는 감지했지만 취소할 기존 일정을 찾지 못함"
                if has_cancel_cue
                else "판단 모델이 일정 취소 의도로 판단했지만 취소할 기존 일정을 찾지 못함"
            ),
            "hold_draft": (
                "어떤 약속을 취소하는지 찾지 못했어요. 일정 이름이나 시간을 알려주시면 바로 정리해 드릴게요!"
            ),
            "decision_model": judgment,
        }

    concrete_change_markers = ("바꿀", "변경", "옮기", "늦", "취소", "대신", "미루", "맞출")
    has_concrete = any(k in text for k in concrete_change_markers)

    ai_override = bool(
        isinstance(ai_analysis, dict)
        and ai_analysis.get("intent")
        and float(ai_analysis.get("confidence") or 0.0) >= 0.5
        and ai_analysis.get("intent") not in {"CHATTER", "NOISE", "ACTION_REQUEST"}
    )
    if model_silent and not ai_override:
        return "SILENT", {
            "reason": (
                f"판단 모델({judgment.get('model') or 'decider-4b'})이 사용자에게 향한 "
                "구체적 약속이 아니라고 판단해 조용히 넘김 "
                f"(intent={model_intent or 'NOISE'}, "
                f"p={judgment.get('intent_probability')}, "
                f"directed={judgment.get('directed_to_user')})"
            ),
            "decision_model": judgment,
        }
    # 1.5. Live message AI is the primary semantic parser for actionable messages.
    # Deterministic NLU below remains for mock/offline mode or when unavailable.
    if message_ai.is_enabled():
        if ai_analysis is None:
            recent_lines: list[str] = []
            for item in (conv_res.get("notifications") or [])[-8:]:
                if not isinstance(item, dict):
                    continue
                item_text = str(item.get("text") or "").strip()
                if not item_text:
                    continue
                speaker = str(item.get("sender") or item.get("room_title") or "").strip()
                recent_lines.append(f"{speaker}: {item_text}" if speaker else item_text)
            ai_analysis = message_ai.analyze_message(
                text,
                context="\n".join(recent_lines),
                today=base_date,
                now=reference_time,
                schedule=blocks,
                near_label=routing.region_label_for_coord(_notification_place_bias()),
            )
        if (
            isinstance(ai_analysis, dict)
            and ai_analysis.get("intent")
            and float(ai_analysis.get("confidence") or 0.0) >= 0.5
        ):
            ai_result = _ai_classify_notification(
                ai_analysis,
                notification,
                blocks,
                conv_res,
                judgment,
            )
            if ai_result is not None:
                return ai_result

    if judgment is None and (
        (any(m in text for m in ("언제 밥 한번", "밥 한번 먹자", "ㅋㅋ", "ㅎㅎ")) and not has_concrete)
        or (is_group and "영수" in text)
    ):
        return "SILENT", {"reason": "단톡방 빈말 또는 제3자 간의 대화로 사용자 일정과 무관함"}

    normalized_text = appointment_nlu.normalize_korean_hours(text)
    parsed_date = appointment_nlu.parse_date(text, base_date)
    current_time = appointment_nlu.parse_time(
        text,
        parsed_date or base_date,
        reference_time=reference_time,
    )
    current_meridiem = current_time.get("meridiem_hint") or appointment_nlu.extract_meridiem(text)
    has_time_word = bool(current_time.get("has_time"))
    has_reschedule_marker = bool(
        appointment_nlu.has_reschedule_cue(text)
        or any(k in text for k in appointment_nlu.RESCHEDULE_MARKERS)
    )
    has_new_marker = bool(
        appointment_nlu.has_appointment_cue(text)
        or any(k in text for k in appointment_nlu.NEW_APPOINTMENT_MARKERS)
    )
    room_ctx = _room_appointment_context(
        conv_res,
        current_id,
        base_date,
        reference_time,
    )
    place_query_text = ""
    ai_place_used = False
    ai_place_trigger = bool(
        judgments.is_plan_intent(judgment)
        or has_new_marker
        or has_reschedule_marker
        or explicit_place
    )
    if place_ai.is_enabled() and ai_place_trigger:
        recent_lines: list[str] = []
        for item in (conv_res.get("notifications") or [])[-6:]:
            if not isinstance(item, dict):
                continue
            item_text = str(item.get("text") or "").strip()
            if not item_text:
                continue
            speaker = str(item.get("sender") or item.get("room_title") or "").strip()
            recent_lines.append(f"{speaker}: {item_text}" if speaker else item_text)
        ai_place = place_ai.extract_place_info(
            text,
            context="\n".join(recent_lines),
            near_label=routing.region_label_for_coord(_notification_place_bias()),
        )
        if (
            isinstance(ai_place, dict)
            and ai_place.get("has_place")
            and float(ai_place.get("confidence") or 0.0) >= 0.45
        ):
            ai_phrase = str(ai_place.get("place") or "").strip()
            ai_query = str(ai_place.get("naver_query") or "").strip()
            if ai_phrase or ai_query:
                explicit_place = ai_phrase or ai_query
                resolved_loc = ai_query or ai_phrase
                place_query_text = ai_query
                ai_place_used = True
    place_explicit = explicit_place
    ctx_available = bool(
        not is_group
        and room_ctx.get("has_cue")
        and (
            room_ctx.get("has_time")
            or room_ctx.get("has_place")
            or room_ctx.get("has_date")
        )
    )
    current_has_signal = bool(
        parsed_date
        or has_time_word
        or place_explicit
        or current_meridiem
        or appointment_nlu.is_affirmative(text)
    )
    context_followup = bool(
        ctx_available and current_has_signal and not has_reschedule_marker
    )

    context_used: list[str] = []
    if ai_place_used:
        context_used.append("place_ai")
    effective_time: dict[str, Any] | None = current_time if has_time_word else None
    if effective_time is None and ctx_available and current_has_signal and room_ctx.get("time"):
        effective_time = dict(room_ctx["time"])
        context_used.append("time")
    effective_date = parsed_date
    if not effective_date and ctx_available and current_has_signal and room_ctx.get("date"):
        effective_date = room_ctx["date"]
        context_used.append("date")
    if not effective_date and effective_time and effective_time.get("has_time"):
        if has_new_marker or ctx_available or (place_explicit and not has_reschedule_marker):
            effective_date = base_date
    if effective_time and effective_time.get("relative") and effective_time.get("start"):
        effective_date = str(effective_time["start"])[:10]
    effective_place = place_explicit
    if (
        not effective_place
        and ctx_available
        and (current_has_signal or has_new_marker)
        and room_ctx.get("place")
    ):
        effective_place = room_ctx["place"]
        context_used.append("place")
    resolved_meridiem = current_meridiem or (
        room_ctx.get("meridiem") if ctx_available else ""
    )
    model_meridiem, model_meridiem_probability = judgments.meridiem_hint(judgment)
    if not resolved_meridiem and model_meridiem and (
        ctx_available or (parsed_date and not is_group)
    ):
        resolved_meridiem = model_meridiem
        context_used.append(f"meridiem:{model_meridiem}")
    if effective_time and effective_time.get("ambiguous_hour") is not None and resolved_meridiem:
        before_mode = str(effective_time.get("meridiem") or "")
        effective_time = dict(effective_time)
        effective_time["meridiem"] = current_meridiem or before_mode or resolved_meridiem
        if not current_meridiem:
            context_used.append("meridiem")
    if effective_time and effective_time.get("ambiguous_hour") is not None:
        effective_time = _apply_meridiem_to_time_info(
            effective_time,
            str(effective_time.get("meridiem") or resolved_meridiem or ""),
            str(effective_date or base_date),
        )
    if effective_date and effective_time and effective_time.get("start"):
        effective_time = _rebase_time_info_date(effective_time, str(effective_date))

    # Check if already reflected in schedule -> NO_CHANGE
    if target_block is not None:
        current_loc = routing.resolve_location_name(target_block.get("location_name", "")) or target_block.get("location_name", "")
        target_hhmm = target_block.get("start_time", "")[11:16]
        target_hour = int(target_hhmm[:2]) if target_hhmm else 19
        target_12h = target_hour - 12 if target_hour > 12 else target_hour
        mentions_same_time = (
            target_hhmm in normalized_text
            or bool(re.search(rf"(?<!\d){target_hour}\s*시", normalized_text))
            or bool(re.search(rf"(?<!\d){target_12h}\s*시", normalized_text))
        )
        mentions_same_loc = resolved_loc == current_loc
        confirmation_words = ("잊지", "이따", "그때 봐", "확인", "맞지", "올 거지")
        if (
            (mentions_same_loc and mentions_same_time and not any(k in text for k in ("바꿀", "변경", "옮기", "말고")))
            or (
                target_related
                and not context_followup
                and any(w in text for w in confirmation_words)
                and not resolved_loc
                and not any(k in text for k in ("바꿀", "변경", "늦"))
            )
        ):
            return "NO_CHANGE", {
                "target_block": target_block,
                "reason": f"이미 시간표에 확정된 {target_block['title']}({target_hhmm}, {current_loc})에 대한 확인 메시지임",
            }

    # 2-1. New appointment detection (must run before generic reschedule fallback)
    contextual_appointment = bool(
        effective_time
        and effective_time.get("has_time")
        and not has_reschedule_marker
        and ctx_available
        and (place_explicit or effective_place)
    )
    context_followup = bool(
        context_followup
        and (
            (effective_time and effective_time.get("has_time"))
            or bool(effective_place)
            or bool(effective_date)
        )
    )
    explicit_full = bool(
        effective_date
        and effective_time
        and effective_time.get("has_time")
        and effective_place
    )
    place = effective_place
    time_info = effective_time or current_time

    matches_existing = False
    if target_block is not None and target_related:
        same_date = bool(effective_date and effective_date == str(target_block.get("date") or ""))
        target_hm = str(target_block.get("start_time") or "")[11:16]
        same_time = False
        if effective_time and effective_time.get("start"):
            same_time = effective_time["start"][11:16] == target_hm
        elif effective_time and effective_time.get("ambiguous_hour") is not None:
            hour = int(effective_time["ambiguous_hour"])
            minute = int(effective_time.get("raw_minute") or 0)
            same_time = target_hm in (
                f"{hour:02d}:{minute:02d}",
                f"{(hour + 12) % 24:02d}:{minute:02d}",
            )
        target_loc = routing.resolve_location_name(
            str(target_block.get("location_name") or "")
        ) or str(target_block.get("location_name") or "")
        same_loc = bool(
            place
            and (
                place == target_loc
                or routing.resolve_location_name(place) == target_loc
                or place in target_loc
                or target_loc in place
            )
        )
        matches_existing = bool(
            (same_date and (same_time or same_loc)) or (same_time and same_loc)
        )

    if (
        is_group
        and not has_reschedule_marker
        and not matches_existing
        and not explicit_full
        and any(k in text for k in appointment_nlu.CHATTER_MARKERS)
        and not parsed_date
    ):
        return "SILENT", {"reason": "단톡방 빈말 또는 제3자 간의 대화로 사용자 일정과 무관함"}

    if model_intent == "CONFIRM_EXISTING" and target_block is not None and not has_reschedule_marker:
        return "NO_CHANGE", {
            "target_block": target_block,
            "reason": "판단 모델이 이미 시간표에 있는 약속에 대한 확인 메시지로 판단함",
            "decision_model": judgment,
        }

    if (
        matches_existing
        and not has_reschedule_marker
        and not any(k in text for k in ("바꿀", "변경", "옮기", "미뤄", "취소", "말고", "다르게"))
    ):
        return "NO_CHANGE", {
            "target_block": target_block,
            "reason": (
                f"이미 시간표에 확정된 {target_block['title']}"
                f"({str(target_block.get('start_time') or '')[11:16]}, "
                f"{target_block.get('location_name', '')}) 약속에 대한 확인 메시지임"
            ),
        }

    model_new_appointment = bool(
        model_plan
        and model_intent in {"NEW_APPOINTMENT", "PLAN_INCOMPLETE"}
    )
    if (
        not has_reschedule_marker
        and not matches_existing
        and (
            has_new_marker
            or explicit_full
            or contextual_appointment
            or context_followup
            or model_new_appointment
        )
    ):
        return "NEW_APPOINTMENT", {
            "date": effective_date,
            "base_date": base_date,
            "time": time_info,
            "place": place,
            "place_query": place_query_text,
            "context_used": context_used,
            "context_messages": len(room_ctx.get("messages") or []),
            "decision_model": judgment,
        }

    # 3. Venue / time / delay change -> ACTION_PROPOSED
    delay_minutes = _parse_delay_minutes(text)
    delay_match = _delay_match_from_text(text)
    if (
        resolved_loc
        or has_time_word
        or delay_minutes is not None
        or (model_intent == "UPDATE_APPOINTMENT" and target_block is not None)
        or (judgment is None and any(k in text for k in ("바꿀", "변경", "맞출", "식당", "터미널")))
    ):
        return "ACTION_PROPOSED", {
            "target_block": target_block,
            "resolved_loc": resolved_loc,
            "place_query": place_query_text,
            "delay_match": delay_match,
            "delay_minutes": delay_minutes,
            "decision_model": judgment,
        }

    # Default Silence by Default
    return "SILENT", {"reason": "구체적인 일정 변경이나 확인 요청이 감지되지 않아 침묵 유지"}


def _persist_and_trace_decision(
    notification: dict[str, Any] | None,
    profile: dict[str, Any],
    tool_calls: list[dict[str, Any]],
    payload: dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    decision_id = f"dec_{uuid.uuid4().hex[:10]}"
    decision_model = payload.get("decision_model") or (metadata or {}).get("decision_model")
    record = {
        "id": decision_id,
        "notification_id": (notification or {}).get("id", ""),
        "decision_type": payload["decision_type"],
        "confidence": payload["confidence"],
        "reason": payload["reason"],
        "evidence": payload.get("evidence", []),
        "tool_calls": tool_calls,
        "route_info": payload.get("route_info"),
        "before_blocks": payload.get("before_blocks", []),
        "after_blocks": payload.get("after_blocks", []),
        "diff_summary": payload.get("diff_summary", ""),
        "reply_draft": payload.get("reply_draft", ""),
        "requires_approval": bool(payload.get("requires_approval", False)),
        "approval_status": payload.get("approval_status", "N/A"),
        "reject_reason": "",
        "trace_file_path": "",
        "decision_model": decision_model if isinstance(decision_model, dict) else None,
    }
    record = apply_feedback_guard(record)
    if metadata and metadata.get("event_type"):
        metadata = {**metadata, "trigger": trigger_kind(str(metadata["event_type"]))}
    trace_path = tracer.save_trace(
        decision_id=decision_id,
        notification=notification,
        profile=profile,
        tool_calls=tool_calls,
        decision=record,
        metadata=metadata,
    )
    record["trace_file_path"] = trace_path
    return db.save_decision(record)


def _refresh_travel_blocks(
    blocks: list[dict[str, Any]],
    profile: dict[str, Any],
    preferred_mode: str | None = None,
    buffer_minutes: int | None = None,
) -> list[dict[str, Any]]:
    """Regenerate automatic bus/walk travel legs across affected days."""
    if not blocks:
        return blocks
    mode = preferred_mode or str(profile.get("preferred_transport") or "TRANSIT")
    buffer_value = (
        int(buffer_minutes)
        if buffer_minutes is not None
        else int(profile.get("buffer_minutes", 20) or 20)
    )
    days = sorted({str(b.get("date") or "") for b in blocks if b.get("date")})
    refreshed = [dict(b) for b in blocks]
    for day in days:
        refreshed = scheduler.auto_plan_day_travel(
            refreshed,
            day=day,
            preferred_mode=mode,
            buffer_minutes=buffer_value,
        )
    return refreshed


def _refresh_sim_travel(
    sim: dict[str, Any],
    profile: dict[str, Any],
    preferred_mode: str | None = None,
    buffer_minutes: int | None = None,
) -> dict[str, Any]:
    if not isinstance(sim, dict):
        return sim
    after_blocks = sim.get("after_blocks") or []
    if not after_blocks:
        return sim
    old_ranges: dict[str, str] = {}
    for block in after_blocks:
        if block.get("flexibility") != "TRAVEL":
            continue
        plan = block.get("travel_plan") or {}
        if not plan.get("auto") and not str(block.get("id") or "").startswith("blk_travel_"):
            continue
        old_start = str(block.get("start_time") or "")[11:16]
        old_end = str(block.get("end_time") or "")[11:16]
        if old_start and old_end:
            old_ranges[str(block.get("id") or "")] = f"{old_start}~{old_end}"
    refreshed = _refresh_travel_blocks(
        after_blocks,
        profile,
        preferred_mode=preferred_mode,
        buffer_minutes=buffer_minutes,
    )
    sim["after_blocks"] = refreshed
    summary = str(sim.get("diff_summary") or "")
    travel_bits: list[str] = []
    for block in refreshed:
        if block.get("flexibility") != "TRAVEL":
            continue
        plan = block.get("travel_plan") or {}
        if not plan.get("auto"):
            continue
        start_hm = str(block.get("start_time") or "")[11:16]
        end_hm = str(block.get("end_time") or "")[11:16]
        if not start_hm or not end_hm:
            continue
        new_range = f"{start_hm}~{end_hm}"
        old_range = old_ranges.get(str(block.get("id") or ""))
        if old_range and old_range in summary:
            summary = summary.replace(old_range, new_range)
            continue
        mode = plan.get("mode") or "TRANSIT"
        if mode == "TAXI":
            label = "택시"
        elif mode == "WALK":
            label = "도보"
        else:
            label = str(plan.get("primary_line") or "버스")
        travel_bits.append(f"{new_range} 총{int(plan.get('total_minutes') or 0)}분 ({label})")
    if travel_bits and summary:
        summary = summary.rstrip() + " 자동 동선: " + ", ".join(travel_bits) + "."
    if summary:
        sim["diff_summary"] = summary
    return sim


def _propose_new_appointment(
    notification: dict[str, Any],
    profile: dict[str, Any],
    today_blocks: list[dict[str, Any]],
    conv_res: dict[str, Any],
    tool_calls: list[dict[str, Any]],
    info: dict[str, Any],
    fallback_note: str = "",
) -> dict[str, Any]:
    """Create a new SOFT appointment block deterministically, or HOLD when ambiguous."""
    room = str(notification.get("room_title", "")).strip()
    sender = str(notification.get("sender", "")).strip()
    text = str(notification.get("text", ""))
    sender_name = sender or room or "상대방"
    tone = str(profile.get("tone") or "casual")
    parsed_date = info.get("date")
    time_info = info.get("time") or {}
    place = info.get("place")
    full_blocks = db.get_schedule() or [dict(b) for b in today_blocks]

    def _hold(
        reason: str,
        draft: str,
        evidence_extra: list[str],
        diff_summary: str,
        runner: str,
        confidence: float = 0.88,
    ) -> dict[str, Any]:
        patch = _invoke_tool(
            propose_schedule_patch,
            {
                "decision_type": "HOLD",
                "confidence": confidence,
                "reason": reason,
                "evidence": [f"수신 원문: {text}", *evidence_extra],
                "diff_summary": diff_summary,
                "reply_draft": draft,
                "before_blocks": full_blocks,
                "after_blocks": full_blocks,
            },
            tool_calls,
        )
        return _persist_and_trace_decision(
            notification,
            profile,
            tool_calls,
            patch,
            metadata={
                "runner": runner,
                "fallback_note": fallback_note,
                "decision_model": info.get("decision_model"),
            },
        )

    if not parsed_date:
        draft = (
            f"{sender_name}님, 언제 약속 잡으실지 날짜를 알려주시면 시간표에 바로 잡아둘게요!"
            if tone == "polite"
            else f"{sender_name}야 언제 만날지 날짜 알려주면 시간표에 바로 잡아둘게!"
        )
        return _hold(
            "새 약속 요청에 날짜 정보가 없어 일정 등록 보류",
            draft,
            ["누락 정보: 날짜"],
            "날짜 정보 부족으로 새 일정 등록 보류",
            "deterministic_new_appointment_hold",
        )

    if not time_info.get("has_time"):
        draft = (
            f"{sender_name}님, {parsed_date} 몇 시에 만날지 알려주시면 시간표에 바로 잡아둘게요!"
            if tone == "polite"
            else f"{sender_name}야 {parsed_date} 몇 시에 볼지 알려주면 시간표에 바로 잡아둘게!"
        )
        return _hold(
            "새 약속 요청에 시각 정보가 없어 일정 등록 보류",
            draft,
            ["누락 정보: 시각"],
            "시각 정보 부족으로 새 일정 등록 보류",
            "deterministic_new_appointment_hold",
        )

    ambiguous_hour = time_info.get("ambiguous_hour")
    resolved_hour: int | None = None
    start_iso = time_info.get("start")
    end_iso = time_info.get("end")
    if ambiguous_hour is not None:
        mode = str(time_info.get("meridiem") or "").upper()
        if mode in {"AM", "PM"}:
            resolved_hour = int(ambiguous_hour)
            if mode == "PM" and resolved_hour < 12:
                resolved_hour += 12
            elif mode == "AM" and resolved_hour == 12:
                resolved_hour = 0
        else:
            resolved_hour = _resolve_ambiguous_hour(
                int(ambiguous_hour),
                None,
                conv_res,
                base_date=str(parsed_date)[:10],
                reference_time=str(notification.get("timestamp") or ""),
            )
        if resolved_hour is None:
            ask_txt = (
                f"말씀하신 {ambiguous_hour}시가 오전 {ambiguous_hour}시인가요, "
                f"오후 {ambiguous_hour}시인가요?"
            )
            return _hold(
                f"{sender_name}의 메시지에서 {ambiguous_hour}시의 오전/오후가 명시되지 않아 확인 필요",
                ask_txt,
                [f"모호한 시각: {ambiguous_hour}시"],
                f"{ambiguous_hour}시 오전/오후 확인 대기",
                "deterministic_ambiguous_meridiem",
                confidence=0.9,
            )
        start_iso, end_iso = appointment_nlu.resolve_ambiguous_time(
            time_info, parsed_date, int(resolved_hour)
        )

    if not place:
        draft = (
            f"{sender_name}님, 어디서 만날지 알려주시면 시간표에 바로 잡아둘게요!"
            if tone == "polite"
            else f"{sender_name}야 어디서 만날까? 장소 알려주면 시간표에 바로 잡아둘게!"
        )
        return _hold(
            "새 약속 요청에 장소 정보가 없어 일정 등록 보류",
            draft,
            ["누락 정보: 장소"],
            "장소 정보 부족으로 새 일정 등록 보류",
            "deterministic_new_appointment_hold",
        )

    if routing.place_validation_active() and routing.is_area_only_name(
        str(info.get("place_query") or place)
    ):
        draft = (
            f"{sender_name}님, '{place}'는 동네 이름이라 정확한 장소를 알 수 없어요. "
            "네이버 지도에 있는 구체적인 장소 이름으로 알려주시면 시간표에 잡아둘게요!"
            if tone == "polite"
            else f"{sender_name}야, '{place}'는 동네 이름이라 어딘지 알 수 없어. "
            "네이버 지도에 있는 구체적인 장소 이름으로 알려줄래?"
        )
        return _hold(
            f"새 약속 장소 '{place}'가 동네 이름뿐이라 구체적 장소 확인 필요",
            draft,
            [f"모호한 장소: {place}", "네이버 지도에서 실제 장소 이름 필요"],
            "구체적인 장소 이름 확인 대기",
            "deterministic_new_appointment_area_only",
            confidence=0.9,
        )

    matched_place: dict[str, Any] | None = None
    if routing.place_validation_active():
        matched_place = _resolve_place(
            str(place),
            search_query=str(info.get("place_query") or "").strip() or None,
        )
        if not matched_place:
            draft = (
                f"{sender_name}님, 그 장소는 네이버 지도에서 확인되지 않아요. "
                "실제로 있는 장소 이름으로 다시 알려주시면 시간표에 잡아둘게요!"
                if tone == "polite"
                else f"{sender_name}야, 그 장소는 네이버 지도에서 안 보여. 실제 장소 이름으로 다시 알려줄래?"
            )
            return _hold(
                f"새 약속 장소 '{place}'가 네이버 지도에서 확인되지 않아 일정 등록 보류",
                draft,
                [f"확인 실패 장소: {place}"],
                "네이버 지도에서 실제 장소를 확인하지 못해 일정 등록 보류",
                "deterministic_new_appointment_unknown_place",
                confidence=0.9,
            )
        place = str(matched_place["name"])
    place_detail = (
        routing.place_detail_label(matched_place)
        if matched_place is not None
        else place
    )

    if not start_iso:
        return _hold(
            "새 약속 요청의 시각을 해석하지 못해 일정 등록 보류",
            f"{sender_name}야 몇 시에 만날지 다시 알려줄래?",
            ["시각 해석 실패"],
            "시각 해석 실패로 새 일정 등록 보류",
            "deterministic_new_appointment_hold",
        )

    start_dt = datetime.fromisoformat(str(start_iso))
    if end_iso:
        end_dt = datetime.fromisoformat(str(end_iso))
    else:
        duration = int(info.get("duration_minutes") or 0) or appointment_nlu.default_duration_minutes(text)
        end_dt = start_dt + timedelta(minutes=duration)
    new_start = start_dt.strftime("%Y-%m-%dT%H:%M:%S")
    new_end = end_dt.strftime("%Y-%m-%dT%H:%M:%S")
    start_hm, end_hm = new_start[11:16], new_end[11:16]

    conflicts = [
        block
        for block in full_blocks
        if str(block.get("date") or "") == parsed_date
        and block.get("flexibility") != "TRAVEL"
        and block.get("status") != "CANCELED"
        and str(block.get("start_time") or "") < new_end
        and str(block.get("end_time") or "") > new_start
    ]
    hard_conflicts = [b for b in conflicts if b.get("flexibility") == "HARD"]
    soft_conflicts = [b for b in conflicts if b.get("flexibility") == "SOFT"]

    if hard_conflicts:
        first = hard_conflicts[0]
        conflict_title = str(first.get("title") or "기존 일정")
        conflict_hm = str(first.get("start_time") or "")[11:16]
        draft = (
            f"{sender_name}님, {parsed_date} {start_hm}에 {place_detail} 약속이 "
            f"{conflict_title}({conflict_hm}) 일정과 겹칩니다. 다른 시간으로 잡을까요, "
            f"아니면 기존 일정을 조정할까요?"
            if tone == "polite"
            else f"{sender_name}야, {parsed_date} {start_hm}에 {place_detail} 약속이 "
            f"{conflict_title}({conflict_hm})이랑 시간이 겹쳐! 다른 시간으로 잡을까, "
            f"아니면 기존 일정을 조정할까?"
        )
        return _hold(
            f"새 약속({parsed_date} {start_hm}~{end_hm})이 확정 일정 "
            f"{conflict_title}({conflict_hm})과 겹쳐 충돌 확인 필요",
            draft,
            [
                f"파싱된 시각: {start_hm}~{end_hm}",
                f"파싱된 장소: {place_detail}",
                f"충돌 일정: {conflict_title} ({conflict_hm})",
            ],
            f"확정 일정과 시간 충돌로 새 일정 등록 보류 ({conflict_title} {conflict_hm})",
            "deterministic_new_appointment_conflict",
            confidence=0.9,
        )

    if matched_place:
        coord = (float(matched_place["lat"]), float(matched_place["lng"]))
    else:
        coord = routing.resolve_coord(place, allow_network=False)
    new_blk = {
        "id": f"blk_{uuid.uuid4().hex[:8]}",
        "date": parsed_date,
        "title": f"{sender_name} 약속",
        "start_time": new_start,
        "end_time": new_end,
        "flexibility": "SOFT",
        "location_name": place,
        "lat": float(coord[0]),
        "lng": float(coord[1]),
        "status": "CONFIRMED",
        "related_room": room,
        "travel_plan": {},
        "updated_at": db.now_iso(),
    }

    recurrence = info.get("recurrence") or appointment_nlu.parse_recurrence(text)
    new_blocks: list[dict[str, Any]] = [new_blk]
    recurring_dates: list[str] = []
    if recurrence:
        try:
            start_dt = datetime.fromisoformat(new_start)
            end_dt = datetime.fromisoformat(new_end)
            duration_min = max(15, int((end_dt - start_dt).total_seconds() // 60))
        except ValueError:
            duration_min = 60
        for date_str in appointment_nlu.next_occurrence_dates(parsed_date, recurrence)[1:]:
            c_start = f"{date_str}T{start_hm}:00"
            c_end = (
                datetime.fromisoformat(c_start) + timedelta(minutes=duration_min)
            ).strftime("%Y-%m-%dT%H:%M:%S")
            hard_conflict = any(
                str(block.get("date") or "") == date_str
                and block.get("flexibility") == "HARD"
                and block.get("status") != "CANCELED"
                and str(block.get("start_time") or "") < c_end
                and str(block.get("end_time") or "") > c_start
                for block in full_blocks
            )
            if hard_conflict:
                continue
            extra = dict(new_blk)
            extra["id"] = f"blk_{uuid.uuid4().hex[:8]}"
            extra["date"] = date_str
            extra["start_time"] = c_start
            extra["end_time"] = c_end
            extra["travel_plan"] = {}
            extra["updated_at"] = db.now_iso()
            new_blocks.append(extra)
            recurring_dates.append(date_str)

    mode = routing.normalize_mode(profile.get("preferred_transport"))
    buffer_minutes = int(profile.get("buffer_minutes", 20) or 20)
    combined = [dict(block) for block in full_blocks] + new_blocks
    for travel_day in [parsed_date, *recurring_dates]:
        combined = scheduler.auto_plan_day_travel(
            combined,
            day=travel_day,
            preferred_mode=mode,
            buffer_minutes=buffer_minutes,
        )
    after_blocks = combined

    is_group = appointment_nlu.is_group_chat(room, sender)
    confidence = 0.8 if is_group else 0.92

    evidence = [
        f"수신 원문: {text}",
        f"파싱된 날짜: {parsed_date}",
        f"파싱된 시각: {start_hm}~{end_hm}",
        f"파싱된 장소: {place_detail}",
        f"새로 잡은 일정 (시간 조정 가능 · 신뢰도 {confidence:.2f})",
    ]
    if info.get("context_used"):
        evidence.append(
            "같은 방 최근 대화에서 이어받은 정보: " + ", ".join(info["context_used"])
        )
    if len(new_blocks) > 1:
        evidence.append(
            f"반복 패턴: {recurrence.get('label')} · 총 {len(new_blocks)}회 "
            f"(첫 일정 {parsed_date})"
        )
    if soft_conflicts:
        conflict_titles = ", ".join(
            f"{b.get('title', '')}({str(b.get('start_time') or '')[11:16]})"
            for b in soft_conflicts
        )
        evidence.append(f"유연 일정 겹침(승인 가능): {conflict_titles}")

    diff_summary = (
        f"새 일정 추가: {new_blk['title']} "
        f"({parsed_date} {start_hm}~{end_hm}, {place_detail})"
    )
    if len(new_blocks) > 1:
        diff_summary += (
            f" · {recurrence.get('label')} 반복 {len(new_blocks)}회 "
            f"({new_blocks[-1]['date']}까지)"
        )
    repeat_suffix = (
        f" {recurrence.get('label')} 반복으로 {len(new_blocks)}회" if len(new_blocks) > 1 else ""
    )
    reply_draft = (
        f"{sender_name}님, {parsed_date} {start_hm}에 {place_detail}에서 뵙기로 "
        f"일정표에 잡아둘게요!{repeat_suffix}"
        if tone == "polite"
        else f"응! {parsed_date} {start_hm}에 {place_detail}에서 보자. 시간표에 바로 잡아둘게!{repeat_suffix}"
    )
    reason = (
        f"{sender_name}의 새 약속 요청 감지 "
        f"({parsed_date} {start_hm}~{end_hm}, {place_detail})"
    )
    if len(new_blocks) > 1:
        reason += f" · {recurrence.get('label')} 반복 {len(new_blocks)}회"

    patch = _invoke_tool(
        propose_schedule_patch,
        {
            "decision_type": "ACTION_PROPOSED",
            "confidence": confidence,
            "reason": reason,
            "evidence": evidence,
            "diff_summary": diff_summary,
            "reply_draft": reply_draft,
            "route_info": None,
            "before_blocks": full_blocks,
            "after_blocks": after_blocks,
        },
        tool_calls,
    )
    return _persist_and_trace_decision(
        notification,
        profile,
        tool_calls,
        patch,
        metadata={
            "runner": "deterministic_new_appointment",
            "fallback_note": fallback_note,
            "decision_model": info.get("decision_model"),
        },
    )


def _run_deterministic_notification_flow(
    notification: dict[str, Any],
    fallback_note: str = "",
    *,
    judgment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tool_calls: list[dict[str, Any]] = []
    room = str(notification.get("room_title", ""))
    sender = str(notification.get("sender", ""))
    text = str(notification.get("text", ""))

    profile = _invoke_tool(get_user_profile, {}, tool_calls)
    sched_res = _invoke_tool(
        get_current_schedule, {"date": db.today_str()}, tool_calls
    )
    conv_res = _invoke_tool(
        get_conversation_history,
        {"room_title": room, "limit": 8, "query": text},
        tool_calls,
    )
    history_res = _invoke_tool(get_action_history, {"limit": 10}, tool_calls)

    blocks: list[dict[str, Any]] = sched_res.get("blocks", [])
    kind, info = _classify_notification(notification, blocks, conv_res, judgment=judgment)
    dm_meta = {
        "fallback_note": fallback_note,
        "decision_model": info.get("decision_model") or judgment,
    }

    if kind == "SILENT":
        patch = _invoke_tool(
            propose_schedule_patch,
            {
                "decision_type": "SILENT",
                "confidence": 0.96,
                "reason": info["reason"],
                "evidence": [f"수신 원문: {sender}({room}) - {text}"],
                "diff_summary": "",
                "reply_draft": "",
                "before_blocks": blocks,
                "after_blocks": blocks,
            },
            tool_calls,
        )
        return _persist_and_trace_decision(
            notification,
            profile,
            tool_calls,
            patch,
            metadata={"runner": "deterministic", **dm_meta},
        )

    if kind == "NO_CHANGE":
        patch = _invoke_tool(
            propose_schedule_patch,
            {
                "decision_type": "NO_CHANGE",
                "confidence": 0.95,
                "reason": info["reason"],
                "evidence": [f"수신 원문: {text}", f"확정 블록 유지: {info['target_block']['title']}"],
                "diff_summary": "변경 사항 없음 (기존 시간표와 동일)",
                "reply_draft": "",
                "before_blocks": blocks,
                "after_blocks": blocks,
            },
            tool_calls,
        )
        return _persist_and_trace_decision(
            notification,
            profile,
            tool_calls,
            patch,
            metadata={"runner": "deterministic", **dm_meta},
        )

    if kind == "HOLD":
        tone = profile.get("tone", "casual")
        draft = info.get("hold_draft") or (
            f"{sender}님, 내일 몇 시에 어디쯤에서 뵐지 알려주시면 일정 확인해 볼게요!"
            if tone == "polite"
            else f"{sender}야 내일 몇 시에 어디서 볼지 알려주면 시간표 확인해볼게!"
        )
        evidence = [
            f"수신 원문: {text}",
            "누락 정보: 구체적 시각 및 장소",
        ]
        if isinstance(info.get("decision_model"), dict):
            dm = info["decision_model"]
            evidence.append(
                f"판단 모델({dm.get('model') or 'decider-4b'}): "
                f"{dm.get('intent') or 'UNKNOWN'} 확률 {dm.get('intent_probability')}"
            )
        patch = _invoke_tool(
            propose_schedule_patch,
            {
                "decision_type": "HOLD",
                "confidence": 0.89,
                "reason": info["reason"],
                "evidence": evidence,
                "diff_summary": "정보 부족으로 시간표 변경 보류",
                "reply_draft": draft,
                "before_blocks": blocks,
                "after_blocks": blocks,
            },
            tool_calls,
        )
        return _persist_and_trace_decision(
            notification,
            profile,
            tool_calls,
            patch,
            metadata={"runner": "deterministic", **dm_meta},
        )

    if kind == "NEW_APPOINTMENT":
        return _propose_new_appointment(
            notification,
            profile,
            blocks,
            conv_res,
            tool_calls,
            info,
            fallback_note,
        )

    if kind == "CANCEL":
        target = info["target_block"]
        after_blocks = [
            {**b, "status": "CANCELED"} if b["id"] == target["id"] else dict(b)
            for b in blocks
            if b.get("id") != f"blk_travel_{target['id']}"
        ]
        tone = profile.get("tone", "casual")
        draft = (
            f"{sender}님, 일정 변경 확인했습니다. 다음에 편하신 날짜로 다시 잡아요."
            if tone == "polite"
            else f"{sender}야 알겠어! 일정 비워둘게, 다음에 편할 때 다시 잡자."
        )
        patch = _invoke_tool(
            propose_schedule_patch,
            {
                "decision_type": "ACTION_PROPOSED",
                "confidence": 0.91,
                "reason": f"{sender}의 취소 요청 감지 ({target['title']})",
                "evidence": [f"수신 원문: {text}"],
                "diff_summary": f"{target['title']} 일정 취소 처리 제안",
                "reply_draft": draft,
                "before_blocks": blocks,
                "after_blocks": after_blocks,
            },
            tool_calls,
        )
        return _persist_and_trace_decision(
            notification,
            profile,
            tool_calls,
            patch,
            metadata={"runner": "deterministic", **dm_meta},
        )

    # ACTION_PROPOSED: reschedule / venue change (or propose new block when schedule is empty)
    ai_time = info.get("ai_time") if isinstance(info.get("ai_time"), dict) else {}
    ai_amb_hour = ai_time.get("ambiguous_hour")
    ai_meridiem = str(ai_time.get("meridiem") or "").upper()
    amb_hour = ai_amb_hour if ai_amb_hour is not None else _find_ambiguous_hour(text)
    resolved_hour = None
    if ai_amb_hour is not None and ai_meridiem in {"AM", "PM"}:
        resolved_hour = int(ai_amb_hour)
        if ai_meridiem == "PM" and resolved_hour < 12:
            resolved_hour += 12
        elif ai_meridiem == "AM" and resolved_hour == 12:
            resolved_hour = 0
    elif amb_hour is not None:
        resolved_hour = _resolve_ambiguous_hour(
            amb_hour,
            info.get("target_block"),
            conv_res,
            base_date=db.today_str(),
            reference_time=str(notification.get("timestamp") or ""),
        )
    if amb_hour is not None and resolved_hour is None:
        sender_name = notification.get("sender") or notification.get("room_title") or "상대방"
        ask_txt = f"말씀하신 {amb_hour}시가 오전 {amb_hour}시인가요, 오후 {amb_hour}시인가요?"
        patch = _invoke_tool(
            propose_schedule_patch,
            {
                "decision_type": "HOLD",
                "confidence": 0.9,
                "reason": f"{sender_name}의 메시지에서 {amb_hour}시의 오전/오후가 명시되지 않아 확인 필요",
                "evidence": [f"수신 원문: {text}"],
                "diff_summary": f"{amb_hour}시 오전/오후 확인 대기",
                "reply_draft": ask_txt,
                "before_blocks": blocks,
                "after_blocks": blocks,
            },
            tool_calls,
        )
        return _persist_and_trace_decision(
            notification,
            profile,
            tool_calls,
            patch,
            metadata={"runner": "deterministic_ambiguous_meridiem", **dm_meta},
        )

    target = info.get("target_block") or (blocks[0] if blocks else None)
    if target is None:
        sender_name = notification.get("sender") or notification.get("room_title") or "상대방"
        raw_location = info.get("resolved_loc")
        matched_empty_place: dict[str, Any] | None = None
        if routing.place_validation_active():
            if raw_location and routing.is_area_only_name(str(raw_location)):
                draft = (
                    f"{sender_name}님, '{raw_location}'는 동네 이름이라 정확한 장소를 알 수 없어요. "
                    "네이버 지도에 있는 구체적인 장소 이름으로 알려주시면 바로 잡아둘게요!"
                    if profile.get("tone") == "polite"
                    else f"{sender_name}야, '{raw_location}'는 동네 이름이라 어딘지 알 수 없어. "
                    "네이버 지도에 있는 구체적인 장소 이름으로 알려줄래?"
                )
                patch = _invoke_tool(
                    propose_schedule_patch,
                    {
                        "decision_type": "HOLD",
                        "confidence": 0.9,
                        "reason": f"새 약속 장소 '{raw_location}'가 동네 이름뿐이라 구체적 장소 확인 필요",
                        "evidence": [f"수신 알림: {text}", f"모호한 장소: {raw_location}"],
                        "diff_summary": "구체적인 장소 이름 확인 대기",
                        "reply_draft": draft,
                        "before_blocks": blocks,
                        "after_blocks": blocks,
                    },
                    tool_calls,
                )
                return _persist_and_trace_decision(
                    notification,
                    profile,
                    tool_calls,
                    patch,
                    metadata={"runner": "deterministic_empty_schedule_area_only", **dm_meta},
                )
            matched_empty_place = (
                _resolve_place(
                    str(raw_location),
                    search_query=str(info.get("place_query") or "").strip() or None,
                )
                if raw_location
                else None
            )
            if not matched_empty_place:
                draft = (
                    f"{sender_name}님, 어디서 만날지 네이버 지도에 실제로 있는 장소로 알려주시면 바로 잡아둘게요!"
                    if profile.get("tone") == "polite"
                    else f"{sender_name}야, 어디서 만날지 실제 장소 이름으로 알려주면 시간표에 바로 잡아둘게!"
                )
                patch = _invoke_tool(
                    propose_schedule_patch,
                    {
                        "decision_type": "HOLD",
                        "confidence": 0.9,
                        "reason": "빈 시간표에 새 약속을 제안할 장소가 네이버 지도에서 확인되지 않음",
                        "evidence": [f"수신 알림: {text}", f"확인 실패 장소: {raw_location or ''}"],
                        "diff_summary": "네이버 지도에서 실제 장소 확인 대기",
                        "reply_draft": draft,
                        "before_blocks": blocks,
                        "after_blocks": blocks,
                    },
                    tool_calls,
                )
                return _persist_and_trace_decision(
                    notification,
                    profile,
                    tool_calls,
                    patch,
                    metadata={"runner": "deterministic_empty_schedule_unknown_place", **dm_meta},
                )
            new_location = str(matched_empty_place["name"])
            coord = (float(matched_empty_place["lat"]), float(matched_empty_place["lng"]))
        else:
            new_location = raw_location or "신부동 터미널"
            coord = routing.get_location_coord(new_location) or (36.8195, 127.1565)
        new_location_detail = (
            routing.place_detail_label(matched_empty_place)
            if matched_empty_place is not None
            else new_location
        )
        new_start, _ = _parse_hhmm_from_text(text, f"{db.today_str()}T19:00:00")
        new_end = (datetime.fromisoformat(new_start) + timedelta(minutes=90)).strftime("%Y-%m-%dT%H:%M:%S")
        new_blk = {
            "id": f"blk_{uuid.uuid4().hex[:8]}",
            "date": new_start[:10],
            "title": f"{sender_name} 약속",
            "start_time": new_start,
            "end_time": new_end,
            "flexibility": "SOFT",
            "location_name": new_location,
            "lat": coord[0],
            "lng": coord[1],
            "status": "CONFIRMED",
            "related_room": notification.get("room_title", ""),
        }
        diff_msg = f"새 일정 추가 제안: {new_blk['title']} ({new_start[11:16]}~{new_end[11:16]}, {new_location_detail})"
        reply_draft = (
            f"{sender_name}님, {new_start[11:16]}에 {new_location_detail}에서 보기로 일정 잡아둘게요!"
            if profile.get("tone") == "polite"
            else f"응! {new_start[11:16]}에 {new_location_detail}에서 보자!"
        )
        patch = propose_schedule_patch.invoke(
            {
                "decision_type": "ACTION_PROPOSED",
                "confidence": 0.9,
                "reason": "빈 시간표에 알림 기반 새 약속 등록 제안",
                "evidence": [f"수신 알림: {text}", f"장소: {new_location_detail}", f"시각: {new_start[11:16]}"],
                "diff_summary": diff_msg,
                "reply_draft": reply_draft,
                "route_info": None,
                "before_blocks": [],
                "after_blocks": [new_blk],
            }
        )
        return _persist_and_trace_decision(
            notification,
            profile,
            tool_calls,
            patch,
            metadata={"runner": "deterministic_empty_schedule", **dm_meta},
        )

    raw_location = info.get("resolved_loc")
    matched_divert_place: dict[str, Any] | None = None
    if raw_location and routing.place_validation_active():
        if routing.is_area_only_name(str(raw_location)):
            sender_name = notification.get("sender") or notification.get("room_title") or "상대방"
            draft = (
                f"{sender_name}님, '{raw_location}'는 동네 이름이라 정확한 장소를 알 수 없어요. "
                "네이버 지도에 있는 구체적인 장소 이름으로 알려주시면 동선을 맞춰드릴게요!"
                if profile.get("tone") == "polite"
                else f"{sender_name}야, '{raw_location}'는 동네 이름이라 어딘지 알 수 없어. "
                "네이버 지도에 있는 구체적인 장소 이름으로 알려줄래?"
            )
            patch = _invoke_tool(
                propose_schedule_patch,
                {
                    "decision_type": "HOLD",
                    "confidence": 0.9,
                    "reason": f"변경 요청 장소 '{raw_location}'가 동네 이름뿐이라 구체적 장소 확인 필요",
                    "evidence": [f"수신 원문: {text}", f"모호한 장소: {raw_location}"],
                    "diff_summary": "구체적인 장소 이름 확인 대기",
                    "reply_draft": draft,
                    "before_blocks": blocks,
                    "after_blocks": blocks,
                },
                tool_calls,
            )
            return _persist_and_trace_decision(
                notification,
                profile,
                tool_calls,
                patch,
                metadata={"runner": "deterministic_area_only_place", **dm_meta},
            )
        matched_divert_place = _resolve_place(
            str(raw_location),
            search_query=str(info.get("place_query") or "").strip() or None,
        )
        if not matched_divert_place:
            sender_name = notification.get("sender") or notification.get("room_title") or "상대방"
            draft = (
                f"{sender_name}님, 그 장소는 네이버 지도에서 확인되지 않아요. 실제 장소로 다시 알려주시면 동선을 맞춰드릴게요!"
                if profile.get("tone") == "polite"
                else f"{sender_name}야, 그 장소는 네이버 지도에서 안 보여. 실제 장소로 다시 알려줄래?"
            )
            patch = _invoke_tool(
                propose_schedule_patch,
                {
                    "decision_type": "HOLD",
                    "confidence": 0.9,
                    "reason": f"변경 요청 장소 '{raw_location}'가 네이버 지도에서 확인되지 않아 보류",
                    "evidence": [f"수신 원문: {text}", f"확인 실패 장소: {raw_location}"],
                    "diff_summary": "네이버 지도에서 실제 장소 확인 대기",
                    "reply_draft": draft,
                    "before_blocks": blocks,
                    "after_blocks": blocks,
                },
                tool_calls,
            )
            return _persist_and_trace_decision(
                notification,
                profile,
                tool_calls,
                patch,
                metadata={"runner": "deterministic_unknown_place", **dm_meta},
            )
        new_location = str(matched_divert_place["name"])
    else:
        new_location = raw_location or target.get("location_name", "신부동 터미널")
    new_location_detail = (
        routing.place_detail_label(matched_divert_place)
        if matched_divert_place is not None
        else new_location
    )
    prev_location = _find_prev_location(blocks, target["id"], target["start_time"])
    transport_mode = routing.normalize_mode(profile.get("preferred_transport"))

    # Respect past rejection feedback when user already rejected workout move
    actions = history_res.get("actions", [])
    rejected_reasons = " ".join(
        str(a.get("user_feedback") or a.get("reject_reason") or "")
        for a in actions
        if a.get("action") == "REJECTED"
    )
    fixed_workout = False
    if "9시" in rejected_reasons or "고정" in rejected_reasons:
        if transport_mode == "TAXI":
            fixed_workout = True

    route_info = _invoke_tool(
        calculate_naver_route,
        {
            "origin": prev_location,
            "destination": new_location,
            "mode": transport_mode,
        },
        tool_calls,
    )

    def _iso_dt(val: str, d_str: str) -> datetime:
        s = str(val or "").strip()
        if "T" not in s and ":" in s:
            hh, mm = s.split(":")[:2]
            s = f"{d_str}T{hh.zfill(2)}:{mm[:2].zfill(2)}:00"
        return datetime.fromisoformat(s)

    t_date = str(target.get("date") or db.today_str())
    norm_target_start = _iso_dt(target["start_time"], t_date).strftime("%Y-%m-%dT%H:%M:%S")
    ai_start_time = str(ai_time.get("start_time") or "").strip()
    if ai_start_time:
        new_start = _iso_dt(ai_start_time, t_date).strftime("%Y-%m-%dT%H:%M:%S")
    elif amb_hour is not None and resolved_hour is not None:
        parsed_start = _iso_dt(norm_target_start, t_date)
        new_start = parsed_start.replace(hour=resolved_hour).strftime("%Y-%m-%dT%H:%M:%S")
    else:
        new_start, _ = _parse_hhmm_from_text(text, norm_target_start)
        if amb_hour is not None and resolved_hour is not None:
            parsed_start = _iso_dt(new_start, t_date)
            if parsed_start.hour == amb_hour:
                new_start = parsed_start.replace(hour=resolved_hour).strftime("%Y-%m-%dT%H:%M:%S")
    delay_minutes = info.get("delay_minutes")
    if delay_minutes is None and info.get("delay_match"):
        delay_minutes = int(info["delay_match"].group(1))
    if delay_minutes:
        base_dt = _iso_dt(target["start_time"], t_date)
        shifted = base_dt + timedelta(minutes=int(delay_minutes))
        new_start = shifted.strftime("%Y-%m-%dT%H:%M:%S")

    dur = _iso_dt(target["end_time"], t_date) - _iso_dt(target["start_time"], t_date)
    new_end = (_iso_dt(new_start, t_date) + dur).strftime("%Y-%m-%dT%H:%M:%S")

    sim = _invoke_tool(
        simulate_reschedule,
        {
            "target_event_id": target["id"],
            "new_start": new_start,
            "new_end": new_end,
            "new_location": new_location,
            "travel_minutes": route_info["duration_minutes"],
            "buffer_minutes": int(profile.get("buffer_minutes", 20)),
            "protect_workout_same_day": bool(profile.get("protect_workout_same_day", True)),
            "transport_mode": transport_mode,
            "fixed_workout_time": fixed_workout,
        },
        tool_calls,
    )
    sim = _refresh_sim_travel(
        sim,
        profile,
        preferred_mode=transport_mode,
        buffer_minutes=int(profile.get("buffer_minutes", 20) or 20),
    )
    if matched_divert_place:
        for block in sim.get("after_blocks") or []:
            if isinstance(block, dict) and block.get("id") == target["id"]:
                block["location_name"] = new_location
                block["lat"] = float(matched_divert_place["lat"])
                block["lng"] = float(matched_divert_place["lng"])

    prev_blocks = [
        b for b in blocks if b["id"] != target["id"] and b.get("start_time", "") < target["start_time"] and b.get("flexibility") != "TRAVEL"
    ]
    prev_end_hhmm = prev_blocks[-1]["end_time"][11:16] if prev_blocks else "18:20"

    draft = _format_reply_draft(
        sender=sender,
        tone=profile.get("tone", "casual"),
        new_location=new_location,
        prev_location=prev_location,
        route=route_info,
        sim=sim,
        prev_end_hhmm=prev_end_hhmm,
        new_location_detail=new_location_detail,
    )

    evidence = [
        f"프로필: {profile.get('name', '')} (버퍼 {profile.get('buffer_minutes', 20)}분)",
        f"동선 계산: {route_info['summary']}",
        f"스케줄 연산: {sim['diff_summary']}",
    ]
    if rejected_reasons:
        evidence.append(f"거절 이력 반영: {rejected_reasons}")

    target_place = str(target.get("location_name") or "")
    place_changed = bool(
        new_location
        and new_location != target_place
        and routing.resolve_location_name(new_location)
        != (routing.resolve_location_name(target_place) or target_place)
    )
    time_changed = new_start[11:16] != norm_target_start[11:16]
    if delay_minutes:
        change_label = f"{int(delay_minutes)}분 지연 통보"
    elif time_changed and place_changed:
        change_label = f"시간·장소 변경 요청({new_start[11:16]}, {new_location})"
    elif time_changed:
        change_label = f"시간 변경 요청({norm_target_start[11:16]} → {new_start[11:16]})"
    elif place_changed:
        change_label = f"장소 변경 요청({new_location})"
    else:
        change_label = "일정 조정 요청"
    evidence.append(f"장소 상세: {new_location_detail}")
    reason = (
        f"{sender}의 {change_label} 감지 · "
        f"{prev_location} 출발 이동 {route_info['duration_minutes']}분 + "
        f"버퍼 {profile.get('buffer_minutes', 20)}분 기준 일정 재계산"
    )

    patch = _invoke_tool(
        propose_schedule_patch,
        {
            "decision_type": "ACTION_PROPOSED",
            "confidence": 0.94,
            "reason": reason,
            "evidence": evidence,
            "diff_summary": sim["diff_summary"],
            "reply_draft": draft,
            "route_info": route_info,
            "before_blocks": sim["before_blocks"],
            "after_blocks": sim["after_blocks"],
        },
        tool_calls,
    )
    return _persist_and_trace_decision(
        notification,
        profile,
        tool_calls,
        patch,
        metadata={"runner": "deterministic", **dm_meta},
    )


def _deterministic_appointment_candidate(
    notification: dict[str, Any],
    *,
    judgment: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return classifier info when deterministic logic sees a new appointment."""
    room = str(notification.get("room_title", ""))
    sender = str(notification.get("sender", ""))
    if appointment_nlu.is_group_chat(room, sender) and not (
        isinstance(judgment, dict) and judgments.is_plan_intent(judgment)
    ):
        return None
    try:
        blocks = db.get_schedule() or []
        recent = {"notifications": db.get_notifications(limit=10, room_title=room or None)}
        kind, info = _classify_notification(notification, blocks, recent, judgment=judgment)
    except Exception:
        return None
    if kind != "NEW_APPOINTMENT":
        return None
    return info


def _deterministic_contextual_appointment(notification: dict[str, Any]) -> bool:
    """True when deterministic context resolution finds a complete new appointment."""
    info = _deterministic_appointment_candidate(notification)
    if not info:
        return False
    return bool(
        info.get("date")
        and info.get("place")
        and (info.get("time") or {}).get("has_time")
    )


def _enforce_naver_place_decision(
    parsed: dict[str, Any],
    before_blocks: list[dict[str, Any]] | None,
) -> tuple[bool, str]:
    """Validate every new/changed appointment place in a live agent decision.

    Returns `(False, bad_place)` when the agent tried to write a place that is
    not registered on NAVER Map; the caller converts that decision to HOLD.
    Valid places are canonicalized to the official NAVER Map name and coords,
    and reply/diff text is expanded with the official address.
    """
    if not routing.place_validation_active():
        return True, ""
    before_by_id = {
        str(block.get("id") or ""): block
        for block in (before_blocks or [])
        if isinstance(block, dict)
    }
    after_blocks = [
        block for block in (parsed.get("after_blocks") or []) if isinstance(block, dict)
    ]
    replacements: dict[str, str] = {}
    for block in after_blocks:
        if block.get("flexibility") == "TRAVEL":
            continue
        raw_name = str(block.get("location_name") or "").strip()
        if not raw_name:
            continue
        previous = before_by_id.get(str(block.get("id") or ""))
        if previous and str(previous.get("location_name") or "").strip() == raw_name:
            continue
        matched = routing.resolve_naver_place(raw_name, near=_notification_place_bias())
        if not matched:
            return False, raw_name
        canonical = str(matched["name"])
        block["location_name"] = canonical
        block["lat"] = float(matched["lat"])
        block["lng"] = float(matched["lng"])
        detail = routing.place_detail_label(matched)
        if canonical != raw_name:
            replacements[raw_name] = detail
        replacements.setdefault(canonical, detail)
    for field in ("diff_summary", "reply_draft", "reason"):
        text = str(parsed.get(field) or "")
        for old, detail in sorted(replacements.items(), key=lambda item: -len(item[0])):
            if old and detail and detail not in text:
                text = text.replace(old, detail)
        parsed[field] = text
    return True, ""


_GENERIC_REPLY_PLACE_WORDS = {
    "카페",
    "식당",
    "맛집",
    "장소",
    "약속",
    "학교",
    "터미널",
    "역",
    "공원",
    "병원",
    "회사",
}


_PLACE_QUESTION_MARKERS = (
    "어디서",
    "어디로",
    "어디에서",
    "어디가 좋",
    "어디로 갈",
    "어디로 잡",
    "장소를 알려",
    "장소 알려",
    "장소도 알려",
    "장소가 어디",
    "장소는 어디",
    "어느 곳",
)


def _enforce_live_chat_places(text: str) -> str:
    """Keep NAVER Map-only place names and expand matched places with their address."""
    if not text or not routing.place_validation_active():
        return text
    if any(marker in text for marker in _PLACE_QUESTION_MARKERS):
        return text
    raw_place = appointment_nlu.extract_place(text)
    if not raw_place or raw_place in _GENERIC_REPLY_PLACE_WORDS:
        return text
    matched = routing.resolve_naver_place(raw_place, near=_notification_place_bias())
    if not matched:
        return (
            "네이버 지도에서 확인되지 않는 장소는 안내할 수 없어요. "
            "실제로 있는 장소 이름을 알려주시면 그 기준으로 다시 안내해 드릴게요."
        )
    canonical = str(matched["name"])
    detail = routing.place_detail_label(matched)
    if detail and detail not in text:
        if canonical and canonical in text:
            return text.replace(canonical, detail, 1)
        if raw_place in text:
            return text.replace(raw_place, detail, 1)
    return text


def run_notification_agent(notification: dict[str, Any]) -> dict[str, Any]:
    """Run LangChain Deep Agent for an incoming notification, with deterministic fallback."""
    fallback_note = ""
    judgment: dict[str, Any] | None = None
    room_context: dict[str, Any] = {}
    if decision_model.is_decision_model_enabled():
        try:
            room_context = room_memory.build_room_context(
                str(notification.get("room_title") or ""),
                query=str(notification.get("text") or ""),
                recent_limit=8,
                rag_limit=4,
                sync_from_db=True,
            )
            relationship = room_context.get("relationship")
            judgment = judgments.judge_notification(
                notification,
                recent_messages=list(room_context.get("recent") or []),
                schedule=db.get_schedule(date=db.today_str()),
                relationship=relationship if isinstance(relationship, dict) else None,
                today=db.today_str(),
                now=db.now_iso(),
            )
        except Exception:
            judgment = None
        if judgments.is_silent_intent(judgment):
            return _run_deterministic_notification_flow(
                notification,
                fallback_note="decision_model_silent",
                judgment=judgment,
            )
    if is_live_llm_configured():
        if not room_context:
            room_context = room_memory.build_room_context(
                str(notification.get("room_title") or ""),
                query=str(notification.get("text") or ""),
                recent_limit=4,
                rag_limit=4,
                sync_from_db=True,
            )
        prompt = (
            "다음 수신 알림을 분석해 적절한 도구를 호출하고 최종 JSON 결정만 반환하라:\n"
            + json.dumps(notification, ensure_ascii=False)
            + "\n\n"
            + str(room_context.get("context") or "")
        )
        live = invoke_live_agent(
            system_prompt=NOTIFICATION_SYSTEM_PROMPT,
            user_prompt=prompt,
            tools=NOTIFICATION_TOOLS,
            timeout_seconds=settings.LIVE_AGENT_TIMEOUT_SECONDS,
        )
        if live.parsed is not None and live.decision_type in _LIVE_DECISION_TYPES:
            parsed = live.parsed
            decision_type = live.decision_type
            profile = db.get_active_profile() or {}
            tool_calls = live.tool_calls

            deterministic_info = _deterministic_appointment_candidate(
                notification, judgment=judgment
            )
            deterministic_complete = bool(
                deterministic_info
                and deterministic_info.get("date")
                and deterministic_info.get("place")
                and (deterministic_info.get("time") or {}).get("has_time")
            )
            deterministic_followup = bool(
                deterministic_info and deterministic_info.get("context_used")
            )
            if deterministic_complete or (
                decision_type in ("SILENT", "HOLD", "NO_CHANGE")
                and deterministic_followup
            ):
                return _run_deterministic_notification_flow(
                    notification,
                    fallback_note=(
                        f"live_{decision_type.lower()}_superseded_by_"
                        + ("contextual_appointment" if deterministic_complete else "followup_answer")
                    ),
                    judgment=judgment,
                )
            if (
                judgment is not None
                and decision_type == "SILENT"
                and judgments.is_plan_intent(judgment)
            ):
                # The decision model sees a plan but the chat LLM chose silence;
                # keep the plan and ask for missing details instead of dropping it.
                return _run_deterministic_notification_flow(
                    notification,
                    fallback_note="live_silent_superseded_by_decision_model_plan",
                    judgment=judgment,
                )

            if decision_type == "ACTION_PROPOSED":
                sim_out = _latest_tool_output(tool_calls, "simulate_reschedule")
                if isinstance(sim_out, dict):
                    if not parsed.get("before_blocks"):
                        parsed["before_blocks"] = sim_out.get("before_blocks", [])
                    if not parsed.get("after_blocks"):
                        parsed["after_blocks"] = sim_out.get("after_blocks", [])
                    if not parsed.get("diff_summary"):
                        parsed["diff_summary"] = sim_out.get("diff_summary", "")
                if parsed.get("after_blocks"):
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
                route_out = _latest_tool_output(tool_calls, "calculate_naver_route")
                if not parsed.get("route_info") and isinstance(route_out, dict):
                    parsed["route_info"] = route_out

            if decision_type == "ACTION_PROPOSED" and parsed.get("after_blocks"):
                before_for_place_check = parsed.get("before_blocks") or db.get_schedule()
                place_ok, bad_place = _enforce_naver_place_decision(
                    parsed, before_for_place_check
                )
                if not place_ok:
                    sender_name = (
                        notification.get("sender")
                        or notification.get("room_title")
                        or "상대방"
                    )
                    draft = (
                        f"{sender_name}님, 네이버 지도에서 확인되지 않는 장소는 일정에 넣을 수 없어요. "
                        "실제로 있는 장소 이름으로 다시 알려주시면 일정에 반영해 드릴게요!"
                    )
                    parsed = {
                        "decision_type": "HOLD",
                        "confidence": 0.9,
                        "reason": f"AI 제안 장소 '{bad_place}'가 네이버 지도에서 확인되지 않아 보류",
                        "evidence": [
                            f"확인 실패 장소: {bad_place}",
                            "네이버 지도에 실제로 등록된 장소만 일정에 사용할 수 있음",
                        ],
                        "diff_summary": "네이버 지도에서 실제 장소 확인 대기",
                        "reply_draft": draft,
                        "before_blocks": before_for_place_check,
                        "after_blocks": before_for_place_check,
                        "route_info": None,
                        "requires_approval": False,
                        "approval_status": "N/A",
                    }
                    decision_type = "HOLD"

            if decision_type == "ACTION_PROPOSED" and not parsed.get("after_blocks"):
                fallback_note = "live_output_missing_blocks"
            else:
                req_approval = decision_type == "ACTION_PROPOSED"
                parsed["requires_approval"] = req_approval
                parsed["approval_status"] = "PENDING" if req_approval else "N/A"
                metadata: dict[str, Any] = {"runner": "deepagents_live"}
                if live.raw_decision_type and live.raw_decision_type != decision_type:
                    metadata["raw_decision_type"] = live.raw_decision_type
                if isinstance(judgment, dict):
                    metadata["decision_model"] = {
                        "model": judgment.get("model"),
                        "intent": judgment.get("intent"),
                        "intent_probability": judgment.get("intent_probability"),
                    }
                return _persist_and_trace_decision(
                    notification,
                    profile,
                    tool_calls,
                    parsed,
                    metadata=metadata,
                )
        else:
            fallback_note = live.error or "live_output_unstructured"

    return _run_deterministic_notification_flow(
        notification,
        fallback_note=fallback_note,
        judgment=judgment,
    )


def _find_free_slots(blocks: list[dict[str, Any]], date: str = "") -> list[str]:
    date = date or db.today_str()
    day_blocks = sorted(
        [b for b in blocks if b.get("date") == date and b.get("status") != "CANCELED"],
        key=lambda b: b["start_time"],
    )
    cursor = f"{date}T09:00:00"
    day_end = f"{date}T23:00:00"
    slots: list[str] = []
    for b in day_blocks:
        if b["start_time"] > cursor:
            slots.append(f"{cursor[11:16]} ~ {b['start_time'][11:16]}")
        if b["end_time"] > cursor:
            cursor = b["end_time"]
    if cursor < day_end:
        slots.append(f"{cursor[11:16]} ~ {day_end[11:16]}")
    return slots


def _build_lambda_context_snapshot() -> str:
    """Build a compact Lambda-style live context snapshot for conversational awareness."""
    today = db.today_str()
    now = db.now_iso()
    profile = db.get_active_profile() or {}
    transport_kor = "택시·자차" if routing.normalize_mode(profile.get("preferred_transport")) == "TAXI" else "대중교통"
    blocks = [b for b in db.get_schedule(date=today) if b.get("flexibility") != "TRAVEL"]
    sched_lines = [
        f"- {b['start_time'][11:16]}~{b['end_time'][11:16]} {b['title']} ({b['location_name']}, 상태:{'완료' if b.get('status') == 'COMPLETED' else '예정'})"
        for b in blocks
    ]
    installed = db.get_installed_plugins()
    plugin_names = {"campus-timetable": "캠퍼스(에타)", "bus-eta": "시내버스 실시간 배차", "toss-notif": "토스 알림 분석"}
    installed_str = ", ".join(plugin_names.get(p, p) for p in installed) if installed else "없음"
    uninstalled_str = ", ".join(v for k, v in plugin_names.items() if k not in installed) or "없음"
    routines = db.get_weekly_routines()
    routine_str = ", ".join(f"매주 {r.get('weekday','')} {r.get('start_time','')} {r.get('title','')}" for r in routines[:4]) or "없음"
    notifs = db.get_notifications(limit=3)
    notif_lines = [
        f"- [{n.get('room_title', '')}] {n.get('sender', '')}: {n.get('text', '')}"
        for n in notifs
    ]
    room_relations = room_memory.relationship_brief(
        [str(n.get("room_title") or "") for n in notifs]
    )
    try:
        people_line = people_graph.people_summary(limit=8)
    except Exception:
        people_line = "없음"
    loc = db.get_device_location()
    if isinstance(loc, dict) and loc.get("lat") is not None and loc.get("lng") is not None:
        raw_lbl = (loc.get("label") or "").strip()
        if not raw_lbl or raw_lbl in {"현재 위치", "내 위치"}:
            raw_lbl = routing.reverse_geocode_naver(float(loc["lat"]), float(loc["lng"]))
        loc_str = raw_lbl or "현재 위치"
    else:
        loc_str = "위치 정보 없음 (권한 허용 필요)"
    persona = db.get_user_persona()
    p_parts = []
    if persona.get("name"):
        p_parts.append(f"이름:{persona['name']}")
    if persona.get("age"):
        p_parts.append(f"나이:{persona['age']}")
    if persona.get("gender"):
        p_parts.append(f"성별:{persona['gender']}")
    if persona.get("school"):
        p_parts.append(f"학교:{persona['school']}")
    if persona.get("major"):
        p_parts.append(f"전공:{persona['major']}")
    if persona.get("home_area"):
        p_parts.append(f"주거지:{persona['home_area']}")
    if persona.get("memo"):
        p_parts.append(f"메모:{persona['memo']}")
    persona_str = " / ".join(p_parts) if p_parts else "미등록"
    missing_fields = [lbl for k, lbl in (("school", "다니는 학교"), ("age", "나이"), ("major", "전공·학년"), ("home_area", "집/주 활동 지역"), ("memo", "선호 시간대·고정 루틴·자주 만나는 지인")) if not persona.get(k)]
    persona_hint = (
        f" (아직 모르는 정보: {', '.join(missing_fields)} — 대화 중 필요할 때마다 먼저 현재 위치 '{loc_str}' 주변을 추천·추측하며 자연스럽게 물어보고, 답을 받으면 save_user_memory로 저장 + OPTIONS: 선택지를 꼭 붙이세요)"
        if missing_fields
        else ""
    )
    return (
        f"[현재 컨텍스트]\n"
        f"- 사용자 정보: {persona_str}{persona_hint}\n"
        f"- 장기 기억 저장소:\n{user_memory.format_memories_for_prompt()}\n"
        f"- 시각: {now} (오늘 {today})\n"
        f"- 기본 이동 수단: {transport_kor}\n"
        f"- 현재 위치: {loc_str}\n"
        f"- 설치된 플러그인: {installed_str} (미설치: {uninstalled_str})\n"
        f"- 주간 루틴: {routine_str}\n"
        f"- 오늘 일정:\n" + ("\n".join(sched_lines) if sched_lines else "- 등록된 일정 없음") + "\n"
        f"- 최근 알림:\n" + ("\n".join(notif_lines) if notif_lines else "- 없음") + "\n"
        f"- 최근 대화방 관계: {room_relations}\n"
        f"- 주변 인물: {people_line}"
    )


def _infer_haru_options(user_message: str, reply_text: str) -> list[str]:
    """Context-matched quick replies when the LLM actually asks a question and omits OPTIONS:."""
    u = user_message.strip().lower()
    r = reply_text.strip()
    is_question = ("?" in r) or any(k in r for k in ("할까요", "될까요", "어때요", "인가요", "있나요", "골라", "선택"))
    if not is_question:
        return []
    if any(k in r for k in ("오전", "오후")) and "시" in r:
        return ["오후가 맞아요", "오전이에요", "시간 다시 말할게"]
    if any(k in r for k in ("종료", "몇 시간", "언제 끝", "소요")):
        return ["1시간 정도", "2시간 정도", "미정이야"]
    if any(k in r for k in ("확정", "반영", "잡아둘", "넣어둘")):
        return ["응, 반영해줘", "시간만 바꿀래", "그대로 둘게"]
    if any(k in u for k in ("에타", "에브리타임", "캠퍼스", "학사")):
        return ["에타 스샷 올릴게", "기본 시간표로 채워줘"]
    if any(k in r for k in ("택시", "대중교통", "버스")):
        return ["대중교통으로 갈게", "택시 탈게"]
    return []


def _split_lambda_options(raw_text: str) -> tuple[str, list[str], str | None, str]:
    """Extract `OPTIONS:`, `PHONE_CONTROL:`, and `INPUT_TYPE:` directive lines."""
    options: list[str] = []
    phone_control: str | None = None
    input_type = ""
    kept: list[str] = []
    for line in raw_text.splitlines():
        t = line.strip()
        if t.upper().startswith("OPTIONS:"):
            rest = t.split(":", 1)[1]
            for opt in rest.split("|"):
                cleaned = opt.strip()
                if cleaned and len(options) < 3:
                    options.append(cleaned)
        elif t.upper().startswith("PHONE_CONTROL:"):
            goal = t.split(":", 1)[1].strip()
            if goal:
                phone_control = goal[:400]
        elif t.upper().startswith("INPUT_TYPE:"):
            val = t.split(":", 1)[1].strip().lower()
            if val in {"number", "text"}:
                input_type = val
        else:
            kept.append(line)
    return "\n".join(kept).strip(), options, phone_control, input_type


_THOUGHT_LINE_RE = re.compile(
    r"(?im)^\s*(?:\*\*)?(?:THOUGHT|생각)(?:\*\*)?\s*[:：]\s*(.+?)\s*$"
)


def _extract_thought_line(text: str) -> tuple[str, str]:
    """Split an optional `THOUGHT: ...` line from assistant output."""
    raw = str(text or "")
    matches = list(_THOUGHT_LINE_RE.finditer(raw))
    if not matches:
        return raw.strip(), ""
    thought = str(matches[-1].group(1) or "").strip()[:300]
    cleaned = _THOUGHT_LINE_RE.sub("", raw)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, thought


def _live_reasoning_text(msgs: list[Any]) -> str:
    """Read provider-supplied reasoning text (DeepSeek reasoning_content) when present."""
    found = ""
    for msg in msgs or []:
        extra = getattr(msg, "additional_kwargs", None) or {}
        for key in ("reasoning_content", "reasoning"):
            value = extra.get(key) if isinstance(extra, dict) else None
            if isinstance(value, str) and value.strip():
                found = value.strip()
        attr_value = getattr(msg, "reasoning_content", None)
        if isinstance(attr_value, str) and attr_value.strip():
            found = attr_value.strip()
    if not found:
        return ""
    line = next((part.strip() for part in found.splitlines() if part.strip()), "")
    return line[:300]


def _build_chat_thought(
    attached_decision: dict[str, Any] | None,
    tool_events: list[dict[str, Any]],
    user_message: str = "",
    reply_text: str = "",
) -> str:
    """Deterministic fallback for the '하루의 생각' line shown under evidence."""
    if attached_decision and str(attached_decision.get("reason") or "").strip():
        return str(attached_decision.get("reason") or "").strip()[:300]
    for event in reversed(tool_events or []):
        tool = str(event.get("tool") or "")
        output = event.get("output")
        if tool not in {"propose_schedule_patch", "request_phone_use"}:
            continue
        if isinstance(output, dict):
            candidate = str(output.get("reason") or "").strip()
            if candidate:
                return candidate[:300]
    names = {str(event.get("tool") or "") for event in (tool_events or [])}
    if "calculate_naver_route" in names and "simulate_reschedule" in names:
        return "이동 시간과 일정 충돌을 먼저 계산해 보고, 무리 없이 지킬 수 있는 방법을 골랐어요."
    if "calculate_naver_route" in names:
        return "현재 위치와 일정을 기준으로 이동 시간을 비교해서 가장 현실적인 경로를 골랐어요."
    if names & {"get_current_schedule", "get_user_profile"}:
        return "지금 일정과 평소 이동 습관을 함께 확인해서 답을 맞췄어요."
    if names & {"request_phone_use", "phone_use"}:
        return "휴대폰에서 직접 확인하는 게 가장 빠르고 정확해 보여서 화면 제어로 넘겼어요."
    if names:
        return "필요한 내용을 직접 확인한 뒤 지금 상황에 맞게 정리해봤어요."
    return ""


def _infer_phone_control(user_message: str, reply_text: str) -> str | None:
    """Fallback when the user asked to control the phone/open an app and the LLM omitted PHONE_CONTROL:."""
    u = (user_message or "").strip()
    ul = u.lower()
    rl = (reply_text or "").lower()
    if any(
        k in ul
        for k in (
            "시간표",
            "일정",
            "약속",
            "루틴",
            "에타 연동",
            "에타 연결",
            "로그인",
            "인간관계",
            "주변 인물",
            "주변인물",
            "인맥",
            "관계 정리",
            "관계 보여",
            "내 사람",
        )
    ):
        return None
    app_verbs = ("열어", "켜줘", "실행", "보여줘", "검색해", "찾아줘", "눌러", "open ", "launch ", "start ", "search ")
    if any(v in ul for v in app_verbs) or (
        any(v in rl for v in ("열어드릴게", "켜드릴게", "검색해드릴게", "실행해드릴게"))
    ):
        return u[:300]
    return None


_CHAT_PARTNER_RE = re.compile(
    r"([가-힣A-Za-z0-9]{1,12}?)(?:이랑|랑|와|과|하고|님과|님랑|한테|에게)"
)
_CHAT_PARTNER_STOP = {
    "나",
    "너",
    "우리",
    "내",
    "저",
    "친구",
    "사람",
    "누구",
    "오늘",
    "내일",
    "약속",
    "시간",
}


def _extract_chat_partner(text: str) -> str:
    """Extract the appointment counterpart from a chat sentence, if obvious."""
    raw = str(text or "")
    for match in _CHAT_PARTNER_RE.finditer(raw):
        candidate = match.group(1).strip()
        if candidate and candidate not in _CHAT_PARTNER_STOP:
            return candidate
    return ""


def _chat_appointment_preflight(
    user_message: str,
    previous_rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Deterministically recognize appointment statements made in Haru chat.

    Returns a payload with a persisted decision, tool calls, and stream events,
    or None when the message is not an appointment declaration/request.
    """
    tool_calls: list[dict[str, Any]] = []
    profile = _invoke_tool(get_user_profile, {}, tool_calls)
    sched_res = _invoke_tool(
        get_current_schedule, {"date": db.today_str()}, tool_calls
    )
    # Chat commands can target future appointments, so use the full schedule.
    blocks = db.get_schedule() or sched_res.get("blocks", [])

    partner = _extract_chat_partner(user_message)
    ai_pre: dict[str, Any] | None = None
    if message_ai.is_enabled():
        prev_lines: list[str] = []
        for row in previous_rows or []:
            role = str(row.get("role") or "")
            content = str(row.get("content") or "").strip()
            if not content or role not in {"user", "assistant"}:
                continue
            speaker = "사용자" if role == "user" else "하루"
            prev_lines.append(f"{speaker}: {content}")
        ai_pre = message_ai.analyze_message(
            user_message,
            context="\n".join(prev_lines),
            today=db.today_str(),
            now=db.now_iso(),
            schedule=blocks,
            near_label=routing.region_label_for_coord(_notification_place_bias()),
        )
        if ai_pre and not partner:
            partner = str(ai_pre.get("partner_name") or "").strip() or partner
    last_assistant = ""
    for row in reversed(previous_rows or []):
        if str(row.get("role") or "") == "assistant":
            last_assistant = str(row.get("content") or "")
            break
    hold_followup_markers = (
        "어디서 만나",
        "어디서 볼",
        "몇 시에 만나",
        "몇 시에 볼",
        "언제 만나",
        "오전 ",
        "오후 ",
    )
    last_assistant_asks_details = any(
        marker in last_assistant for marker in hold_followup_markers
    )
    if not partner and not message_ai.is_enabled():
        if last_assistant_asks_details:
            for row in reversed(previous_rows or []):
                if str(row.get("role") or "") != "user":
                    continue
                candidate_partner = _extract_chat_partner(
                    str(row.get("content") or "")
                )
                if candidate_partner:
                    partner = candidate_partner
                    break

    context_notifications: list[dict[str, Any]] = []
    for row in previous_rows or []:
        if str(row.get("role") or "") != "user":
            continue
        content = str(row.get("content") or "").strip()
        if not content or content == user_message:
            continue
        row_partner = _extract_chat_partner(content)
        context_notifications.append(
            {
                "id": str(row.get("id") or ""),
                "room_title": row_partner or partner or "chat",
                "sender": row_partner or partner or "chat",
                "text": content,
                "timestamp": str(row.get("created_at") or ""),
            }
        )

    room = partner or "상대방"
    synthetic = {
        "id": "",
        "package_name": "app.chat",
        "room_title": room,
        "sender": room,
        "text": user_message,
        "timestamp": db.now_iso(),
    }
    conv_res = {"notifications": context_notifications}
    chat_judgment = judgments.judge_chat_message(
        user_message,
        recent_chat=previous_rows,
        schedule=blocks,
        today=db.today_str(),
        now=db.now_iso(),
    )
    strong_cancel_cues = ("취소", "미루자", "못 볼 것 같", "못 만날 것 같", "안 갈래", "못 가")
    has_chat_cancel_cue = any(k in user_message for k in strong_cancel_cues)
    if chat_judgment is not None and not message_ai.is_enabled():
        intent = str(chat_judgment.get("intent") or "")
        probability = float(chat_judgment.get("intent_probability") or 0.0)
        concrete = chat_judgment.get("has_concrete_plan", 1.0)
        concrete_value = float(concrete) if concrete is not None else 1.0
        # Vague social invites like "언제 밥 한번 먹자 ㅋㅋㅋ" are not plans.
        if (
            intent == "PLAN_INCOMPLETE"
            and concrete_value < 0.40
            and not last_assistant_asks_details
        ):
            return None
        if (
            not judgments.is_plan_intent(chat_judgment)
            and not has_chat_cancel_cue
            and intent != "UPDATE_APPOINTMENT"
            and probability >= 0.60
        ):
            return None
    kind, info = _classify_notification(
        synthetic, blocks, conv_res, judgment=chat_judgment, ai_analysis=ai_pre
    )
    if kind in {"CANCEL", "ACTION_PROPOSED"} or (
        kind == "HOLD" and (has_chat_cancel_cue or judgments.is_plan_intent(chat_judgment))
    ):
        decision = _run_deterministic_notification_flow(
            synthetic,
            fallback_note=f"chat_deterministic_{kind.lower()}",
            judgment=chat_judgment,
        )
        if decision.get("decision_type") == "ACTION_PROPOSED" and decision.get("approval_status") == "PENDING":
            try:
                from backend.main import _approve_decision

                approved = _approve_decision(str(decision.get("id") or ""))
                if approved:
                    decision = approved
            except Exception:
                pass
        if decision.get("decision_type") not in {"ACTION_PROPOSED", "HOLD"}:
            return None
        if decision.get("decision_type") == "ACTION_PROPOSED" and decision.get("approval_status") == "APPROVED":
            if kind == "CANCEL":
                reply_text = (
                    "약속 취소해뒀어요!"
                    "\n\n---\n\n"
                    f"{decision.get('diff_summary') or '일정에서 비워뒀어요.'}"
                )
            else:
                reply_text = (
                    "일정 바꿔뒀어요!"
                    "\n\n---\n\n"
                    f"{decision.get('diff_summary') or '시간표에 반영했어요.'}"
                )
        else:
            reply_text = str(decision.get("reply_draft") or "확인이 조금 필요해요.")
        return {
            "decision": decision,
            "tool_calls": decision.get("tool_calls") or tool_calls,
            "reply_text": reply_text,
        }
    if kind != "NEW_APPOINTMENT":
        return None
    has_field = bool(
        info.get("date")
        or info.get("place")
        or (info.get("time") or {}).get("has_time")
        or info.get("context_used")
    )
    if (
        not has_field
        and "약속" not in user_message
        and not judgments.is_plan_intent(chat_judgment)
    ):
        return None

    decision = _propose_new_appointment(
        synthetic,
        profile,
        blocks,
        conv_res,
        tool_calls,
        info,
        fallback_note="chat_deterministic_appointment",
    )
    if decision.get("decision_type") == "ACTION_PROPOSED":
        try:
            from backend.main import _approve_decision

            approved = _approve_decision(str(decision.get("id") or ""))
            if approved:
                decision = approved
                tool_calls = decision.get("tool_calls") or tool_calls
        except Exception:
            pass
    if decision.get("decision_type") not in {"ACTION_PROPOSED", "HOLD"}:
        return None
    if decision.get("decision_type") == "ACTION_PROPOSED" and decision.get("approval_status") == "APPROVED":
        reply_text = (
            "일정표에 바로 잡아뒀어요!"
            "\n\n---\n\n"
            f"{decision.get('diff_summary') or '새 약속을 등록했어요.'}"
        )
    elif decision.get("decision_type") == "HOLD":
        reason = str(decision.get("reason") or "")
        if "장소" in reason:
            reply_text = "어디서 만나기로 했어? 장소를 알려주면 일정표에 바로 잡아줄게!"
        elif "날짜" in reason:
            reply_text = "언제 만나기로 했어? 날짜를 알려주면 일정표에 바로 잡아줄게!"
        elif "오전/오후" in reason:
            reply_text = str(decision.get("reply_draft") or "몇 시에 만날지 알려줄래?")
        elif "시각" in reason:
            reply_text = "몇 시에 만나기로 했어? 시간을 알려주면 일정표에 바로 잡아줄게!"
        else:
            reply_text = str(decision.get("reply_draft") or "확인이 조금 필요해요.")
    else:
        reply_text = str(decision.get("reply_draft") or "확인이 조금 필요해요.")
    return {
        "decision": decision,
        "tool_calls": tool_calls,
        "reply_text": reply_text,
    }


def _format_people_chat_reply(people: list[dict[str, Any]], total: int) -> str:
    """Pretty chat summary for the consolidated personal relationship graph."""
    if not people:
        return (
            "아직 정리된 인간관계가 없어요."
            "\n\n---\n\n"
            "카톡 알림이 들어오면 채팅창별로 모아서 누가 어떤 사람인지 정리해드릴게요."
        )
    counts: dict[str, int] = {}
    for person in people:
        rel = person.get("relationship") or {}
        label = str(rel.get("label") or "미분류")
        counts[label] = counts.get(label, 0) + 1
    summary = " · ".join(f"{label} {count}" for label, count in counts.items())
    blocks = [f"지금까지 정리된 주변 인물은 **{total}명**이에요." + (f"\n{summary}" if summary else "")]
    shown = people[:6]
    for start in range(0, len(shown), 3):
        chunk_blocks: list[str] = []
        for person in shown[start : start + 3]:
            name = str(person.get("display_name") or "이름 없음")
            rel = person.get("relationship") or {}
            label = str(rel.get("label") or "미분류")
            aliases = [
                str(alias)
                for alias in (person.get("aliases") or [])
                if str(alias) and str(alias) not in {name, str(person.get("canonical_name") or "")}
            ]
            alias_txt = f" · 별칭 {', '.join(aliases[:2])}" if aliases else ""
            rooms = person.get("rooms") or []
            room_txt = ", ".join(
                str(room.get("room_title") or "") + (" (단체)" if room.get("is_group") else "")
                for room in rooms[:3]
                if str(room.get("room_title") or "")
            )
            facts = [str(f) for f in (person.get("memory_facts") or []) if str(f or "").strip()]
            lines = [f"**{name}** · {label}{alias_txt}"]
            if room_txt:
                lines.append(f"• 함께한 방: {room_txt}")
            if facts:
                lines.append(f"• 기억: {facts[0]}")
            chunk_blocks.append("\n".join(lines))
        if chunk_blocks:
            blocks.append("\n\n".join(chunk_blocks))
    if total > len(shown):
        blocks.append(f"외 {total - len(shown)}명이 더 있어요.")
    blocks.append("`인서`, `누나`, `그 친구`처럼 대충 불러도 누군지 찾아드려요.")
    return "\n\n---\n\n".join(blocks)


async def stream_pi_chat(user_message: str) -> AsyncIterator[dict[str, Any]]:
    """Stream tool events, tokens, decision card, and completion payload as SSE events."""
    prev_rows = db.get_chat_messages(limit=6)
    context_rows = db.get_chat_messages(limit=200)[-12:]
    prev_assistant = next((str(r.get("content") or "") for r in reversed(prev_rows) if r.get("role") == "assistant"), "")
    db.save_chat_message("user", user_message)
    if onboarding.is_active():
        ob_result = onboarding.handle_answer(user_message)
        if ob_result is not None:
            ob_reply = str(ob_result.get("plain_reply") or "")
            for idx in range(0, len(ob_reply), 24):
                part = ob_reply[idx : idx + 24]
                yield {"event": "token", "data": {"text": part}}
                await asyncio.sleep(0.01)
            yield {
                "event": "done",
                "data": {
                    "message": ob_result.get("message"),
                    "decision": None,
                    "route_info": None,
                    "options": ob_result.get("options") or [],
                    "input_type": ob_result.get("input_type") or "text",
                    "thought": "",
                    "phone_control": "",
                    "phone_use_task": None,
                },
            }
            return
    await asyncio.to_thread(user_memory.extract_and_save_memories, user_message, prev_assistant)
    tool_events: list[dict[str, Any]] = []
    attached_decision: dict[str, Any] | None = None
    latest_route_info: dict[str, Any] | None = None
    chunks: list[str] = []
    thought = ""
    preflight_done = False

    preflight = _chat_appointment_preflight(user_message, context_rows)
    if preflight:
        preflight_done = True
        attached_decision = preflight["decision"]
        tool_calls = preflight.get("tool_calls") or []
        tool_events.extend(tool_calls)
        for call in tool_calls:
            yield {
                "event": "tool_start",
                "data": {"tool": call.get("tool", ""), "input": call.get("input", {})},
            }
            yield {
                "event": "tool_end",
                "data": {
                    "tool": call.get("tool", ""),
                    "output": call.get("output"),
                    "duration_ms": call.get("duration_ms", 1),
                },
            }
        yield {"event": "decision", "data": attached_decision}
        reply_text = str(preflight.get("reply_text") or "")
        for idx in range(0, len(reply_text), 24):
            part = reply_text[idx : idx + 24]
            chunks.append(part)
            yield {"event": "token", "data": {"text": part}}
            await asyncio.sleep(0.01)

    url_ctx = ""
    url_match = re.search(r"https?://[^\s<>'\"]+", user_message)
    if url_match:
        target_url = url_match.group(0)
        try:
            import httpx as _httpx

            async with _httpx.AsyncClient(timeout=6.0, follow_redirects=True) as _cli:
                _r = await _cli.get(target_url, headers={"User-Agent": "Mozilla/5.0 PulseRoute/1.0"})
                _html = _r.text[:50000]
                _tm = re.search(r"<title[^>]*>([\s\S]*?)</title>", _html, re.IGNORECASE)
                _title = re.sub(r"\s+", " ", _tm.group(1)).strip() if _tm else target_url
                _body = re.sub(r"<(script|style|noscript)[^>]*>[\s\S]*?</\1>", " ", _html, flags=re.IGNORECASE)
                _body = re.sub(r"<[^>]+>", " ", _body)
                _body = re.sub(r"\s+", " ", _body).strip()[:450]
                url_ctx = f"\n\n[첨부 링크 요약]\n- URL: {target_url}\n- 제목: {_title}\n- 본문 요약: {_body}"
        except Exception:
            pass

    live_succeeded = False
    if not preflight_done and is_live_llm_configured():
        try:
            ctx_prompt = f"{PI_CHAT_SYSTEM_PROMPT}\n\n{_build_lambda_context_snapshot()}{url_ctx}"
            agent = _build_deep_agent(ctx_prompt, streaming=True)
            history_rows = db.get_chat_messages(limit=12)
            conv_msgs: list[dict[str, str]] = []
            for row in history_rows:
                r = row.get("role")
                c = (row.get("content") or "").strip()
                if r in {"user", "assistant"} and c:
                    conv_msgs.append({"role": r, "content": c})
            if not conv_msgs or conv_msgs[-1].get("content") != user_message:
                conv_msgs.append({"role": "user", "content": user_message})
            res = await asyncio.to_thread(
                agent.invoke,
                {"messages": conv_msgs},
            )
            msgs = res.get("messages", [])
            live_tools = _collect_live_tool_calls(msgs)
            if live_tools:
                tool_events.extend(live_tools)
            route_output = _latest_tool_output(live_tools, "calculate_naver_route")
            if isinstance(route_output, dict) and "duration_minutes" in route_output:
                latest_route_info = route_output
            text = getattr(msgs[-1], "content", "") if msgs else ""
            text, inline_thought = _extract_thought_line(text)
            text = _enforce_live_chat_places(text)
            if inline_thought:
                thought = inline_thought
            else:
                reasoning = _live_reasoning_text(msgs)
                if reasoning:
                    thought = reasoning
            if text:
                live_succeeded = True
                for i in range(0, len(text), 24):
                    part = text[i : i + 24]
                    chunks.append(part)
                    yield {"event": "token", "data": {"text": part}}
                    await asyncio.sleep(0.01)
        except Exception:
            live_succeeded = False

    if not preflight_done and not live_succeeded:
        msg_lower = user_message.strip()
        profile = get_user_profile.invoke({})
        yield {"event": "tool_start", "data": {"tool": "get_user_profile", "input": {}}}
        yield {
            "event": "tool_end",
            "data": {"tool": "get_user_profile", "output": profile, "duration_ms": 2},
        }
        tool_events.append({"tool": "get_user_profile", "input": {}, "output": profile, "duration_ms": 2})

        today = db.today_str()
        sched = get_current_schedule.invoke({"date": today})
        yield {
            "event": "tool_start",
            "data": {"tool": "get_current_schedule", "input": {"date": today}},
        }
        yield {
            "event": "tool_end",
            "data": {"tool": "get_current_schedule", "output": sched, "duration_ms": 2},
        }
        tool_events.append(
            {
                "tool": "get_current_schedule",
                "input": {"date": today},
                "output": sched,
                "duration_ms": 2,
            }
        )

        blocks = sched.get("blocks", [])
        target = _pick_target_block(blocks, {"room_title": "민수", "sender": "민수", "text": msg_lower}) or (
            blocks[1] if len(blocks) > 1 else (blocks[0] if blocks else None)
        )
        prev_loc = _find_prev_location(blocks, target["id"], target["start_time"]) if target else "대학 캠퍼스"
        latest_dec = next(iter(db.get_decisions(limit=1)), None)
        target_loc = "신부동 터미널"
        if latest_dec and latest_dec.get("route_info"):
            target_loc = latest_dec["route_info"].get("destination") or target_loc
        elif routing.resolve_location_name(msg_lower):
            target_loc = routing.resolve_location_name(msg_lower) or target_loc

        if any(k in msg_lower for k in ("인간관계", "주변 인물", "주변인물", "인맥", "관계 정리", "관계 보여", "내 사람")):
            yield {"event": "tool_start", "data": {"tool": "resolve_person", "input": {}}}
            people_res = people_graph.resolve_person("", limit=20, sync_from_db=True)
            yield {
                "event": "tool_end",
                "data": {"tool": "resolve_person", "output": people_res, "duration_ms": 2},
            }
            tool_events.append(
                {
                    "tool": "resolve_person",
                    "input": {},
                    "output": people_res,
                    "duration_ms": 2,
                }
            )
            people_list = people_graph.human_people(
                [
                    candidate.get("person")
                    for candidate in (people_res.get("candidates") or [])
                    if isinstance(candidate, dict)
                    and isinstance(candidate.get("person"), dict)
                ]
            )
            reply_text = _format_people_chat_reply(
                people_list,
                len(people_list),
            )
        elif any(k in msg_lower for k in ("어디 갈", "어디갈", "어디서 보", "어디로 갈", "장소 추천", "추천해", "맛집", "카페")):
            mode = routing.normalize_mode(profile.get("preferred_transport"))
            mode_kor = "택시" if mode == "TAXI" else "대중교통"
            live_loc = db.get_device_location()
            origin_loc = (
                (live_loc.get("label") or "현재 위치")
                if live_loc and live_loc.get("lat") is not None
                else (blocks[-1].get("location_name", "대학 캠퍼스") if blocks else "대학 캠퍼스")
            )
            area = str((live_loc or {}).get("label") or "").strip()
            query = f"{area} 맛집" if area and area not in {"현재 위치", "내 위치"} else "천안 맛집"
            places = routing.search_places(query, limit=3)
            if places:
                lines = [
                    f"현재 동선({origin_loc} 출발 · {mode_kor} 기준)에 맞춰 네이버 지도에서 실제 장소 3곳을 골라봤어요."
                ]
                for idx, place in enumerate(places, start=1):
                    route_out = calculate_naver_route.invoke(
                        {
                            "origin": "현재 위치" if live_loc else origin_loc,
                            "destination": place["name"],
                            "mode": mode,
                        }
                    )
                    addr = f"\n• 주소: {place['address']}" if place.get("address") else ""
                    lines.append(
                        f"{idx}. **{place['name']}** ({place.get('category') or '장소'}){addr}\n"
                        f"• 예상 이동: {route_out.get('duration_minutes', 0)}분 ({float(route_out.get('distance_km', 0)):.1f}km)"
                    )
                lines.append("이 중에서 마음에 드는 곳이나 선호하는 분위기(식사/카페/조용한 곳)가 있나요? 골라주시면 시간표에 바로 잡아둘게요.")
                reply_text = "\n\n".join(lines)
            else:
                reply_text = (
                    "네이버 지도에서 실제 장소를 확인하지 못했어요. "
                    "지역이나 찾는 종류(예: 천안역 맛집, 신부동 카페)를 알려주시면 실제 장소만 골라 추천할게요."
                )
        elif any(k in msg_lower for k in ("빈 시간", "여유", "빈시간", "언제 비")):
            slots = _find_free_slots(blocks)
            slot_lines = "\n".join(f"• {slot}" for slot in slots)
            reply_text = (
                f"오늘({today[5:7]}월 {today[8:10]}일) 비어 있는 시간부터 바로 확인해볼게요."
                f"\n\n---\n\n"
                f"**오늘 여유 시간대**\n{slot_lines}"
                f"\n\n---\n\n"
                f"이 시간대에 새로 넣고 싶은 일정이나 잠깐 들를 곳이 있나요?"
            )
        elif any(k in msg_lower for k in ("운동 9시", "운동 고정", "9시 고정", "헬스장 고정")):
            # Check fixed workout constraint: switch to TAXI + buffer 5 if needed to keep 19:00 & 21:00
            route_in = {"origin": prev_loc, "destination": target_loc, "mode": "TAXI"}
            yield {"event": "tool_start", "data": {"tool": "calculate_naver_route", "input": route_in}}
            route_out = calculate_naver_route.invoke(route_in)
            yield {
                "event": "tool_end",
                "data": {"tool": "calculate_naver_route", "output": route_out, "duration_ms": 3},
            }
            tool_events.append({"tool": "calculate_naver_route", "input": route_in, "output": route_out, "duration_ms": 3})

            sim_in = {
                "target_event_id": target["id"],
                "new_start": f"{target['date']}T19:00:00",
                "new_end": f"{target['date']}T20:30:00",
                "new_location": target_loc,
                "travel_minutes": route_out["duration_minutes"],
                "buffer_minutes": 5,
                "protect_workout_same_day": True,
                "transport_mode": "TAXI",
                "fixed_workout_time": True,
            }
            yield {"event": "tool_start", "data": {"tool": "simulate_reschedule", "input": sim_in}}
            sim_out = simulate_reschedule.invoke(sim_in)
            sim_out = _refresh_sim_travel(
                sim_out,
                profile,
                preferred_mode=sim_in.get("transport_mode"),
                buffer_minutes=sim_in.get("buffer_minutes"),
            )
            yield {
                "event": "tool_end",
                "data": {"tool": "simulate_reschedule", "output": sim_out, "duration_ms": 2},
            }
            tool_events.append({"tool": "simulate_reschedule", "input": sim_in, "output": sim_out, "duration_ms": 2})

            draft = _format_reply_draft(
                sender=target.get("related_room") or "민수",
                tone=profile.get("tone", "casual"),
                new_location=target_loc,
                prev_location=prev_loc,
                route=route_out,
                sim=sim_out,
                prev_end_hhmm="18:20",
            )
            patch = propose_schedule_patch.invoke(
                {
                    "decision_type": "ACTION_PROPOSED",
                    "confidence": 0.95,
                    "reason": "21:00 헬스장 운동 고정 제약을 반영해 택시(15분) 기준 19:00 정시 도착안으로 재조정",
                    "evidence": [
                        "사용자 제약: 21:00 헬스장 운동 고정",
                        f"동선 계산: {route_out['summary']}",
                        f"스케줄 연산: {sim_out['diff_summary']}",
                    ],
                    "diff_summary": sim_out["diff_summary"],
                    "reply_draft": draft,
                    "route_info": route_out,
                    "before_blocks": sim_out["before_blocks"],
                    "after_blocks": sim_out["after_blocks"],
                }
            )
            attached_decision = _persist_and_trace_decision(
                None,
                profile,
                tool_events,
                patch,
                metadata={"runner": "pi_chat_override", "user_message": user_message},
            )
            db.add_action_history(attached_decision["id"], "CHAT_OVERRIDE", user_message)
            yield {"event": "decision", "data": attached_decision}
            reply_text = (
                "9시 운동을 꼭 지키는 방향으로 바로 다시 계산해봤어요."
                "\n\n---\n\n"
                f"1. **이동 수단 비교**\n"
                f"• 대중교통(35분)을 타면 19:20 이후 도착해서 21:00 운동과 겹쳐요.\n"
                f"• 택시({route_out['duration_minutes']}분, 버퍼 5분)로 바꾸면 **{target_loc} 19:00 정시 도착**이 가능해요.\n\n"
                f"2. **결과**\n"
                f"• 21:00 헬스장 운동 시간을 그대로 지킬 수 있어요."
                "\n\n---\n\n"
                "이대로 시간표에 반영할까요, 아니면 19:00 약속 시간을 조금 늦추는 쪽이 더 편하실까요?"
            )
        elif any(k in msg_lower for k in ("택시", "버스", "대중교통", "다시 계산", "다시 짜")):
            use_taxi = "택시" in msg_lower
            mode = "TAXI" if use_taxi else "TRANSIT"
            buf = 5 if use_taxi else int(profile.get("buffer_minutes", 20))
            if not use_taxi and buf < 15:
                buf = 20

            route_in = {"origin": prev_loc, "destination": target_loc, "mode": mode}
            yield {"event": "tool_start", "data": {"tool": "calculate_naver_route", "input": route_in}}
            route_out = calculate_naver_route.invoke(route_in)
            yield {
                "event": "tool_end",
                "data": {"tool": "calculate_naver_route", "output": route_out, "duration_ms": 3},
            }
            tool_events.append({"tool": "calculate_naver_route", "input": route_in, "output": route_out, "duration_ms": 3})

            sim_in = {
                "target_event_id": target["id"],
                "new_start": f"{target['date']}T19:00:00",
                "new_end": f"{target['date']}T20:30:00",
                "new_location": target_loc,
                "travel_minutes": route_out["duration_minutes"],
                "buffer_minutes": buf,
                "protect_workout_same_day": bool(profile.get("protect_workout_same_day", True)),
                "transport_mode": mode,
                "fixed_workout_time": False,
            }
            yield {"event": "tool_start", "data": {"tool": "simulate_reschedule", "input": sim_in}}
            sim_out = simulate_reschedule.invoke(sim_in)
            sim_out = _refresh_sim_travel(
                sim_out,
                profile,
                preferred_mode=sim_in.get("transport_mode"),
                buffer_minutes=sim_in.get("buffer_minutes"),
            )
            yield {
                "event": "tool_end",
                "data": {"tool": "simulate_reschedule", "output": sim_out, "duration_ms": 2},
            }
            tool_events.append({"tool": "simulate_reschedule", "input": sim_in, "output": sim_out, "duration_ms": 2})

            draft = _format_reply_draft(
                sender=target.get("related_room") or "민수",
                tone=profile.get("tone", "casual"),
                new_location=target_loc,
                prev_location=prev_loc,
                route=route_out,
                sim=sim_out,
                prev_end_hhmm="18:20",
            )
            mode_kor = "택시" if mode == "TAXI" else "대중교통"
            patch = propose_schedule_patch.invoke(
                {
                    "decision_type": "ACTION_PROPOSED",
                    "confidence": 0.96,
                    "reason": f"사용자 요청으로 {mode_kor}({route_out['duration_minutes']}분, 버퍼 {buf}분) 기준 재계산",
                    "evidence": [
                        f"동선 계산: {route_out['summary']}",
                        f"스케줄 연산: {sim_out['diff_summary']}",
                    ],
                    "diff_summary": sim_out["diff_summary"],
                    "reply_draft": draft,
                    "route_info": route_out,
                    "before_blocks": sim_out["before_blocks"],
                    "after_blocks": sim_out["after_blocks"],
                }
            )
            attached_decision = _persist_and_trace_decision(
                None,
                profile,
                tool_events,
                patch,
                metadata={"runner": "pi_chat_override", "user_message": user_message},
            )
            db.add_action_history(attached_decision["id"], "CHAT_OVERRIDE", user_message)
            yield {"event": "decision", "data": attached_decision}
            reply_text = (
                f"{mode_kor} 기준으로 동선을 다시 잡아봤어요."
                "\n\n---\n\n"
                f"**{prev_loc} → {target_loc}**\n"
                f"• 예상 이동: {route_out['duration_minutes']}분 ({route_out['distance_km']:.1f}km)\n"
                f"• 적용 버퍼: {buf}분\n"
                f"• 변경 요약: {sim_out['diff_summary']}"
                "\n\n---\n\n"
                "아래 변경안과 답장 초안 확인해보시고, 괜찮으면 바로 반영해드릴게요. 다른 조건도 더 맞춰볼까요?"
            )
        elif any(k in msg_lower for k in ("안녕", "하이", "반가", "하루", "누구", "뭐해")):
            reply_text = "안녕하세요! 무슨 일 있으세요? 일정이나 동선 볼 일 있으면 편하게 말씀해주세요."
        elif any(k in msg_lower for k in ("고마", "감사", "좋아", "오키", "응", "알겠")):
            reply_text = (
                "좋아요! 제가 계속 백그라운드에서 알림이랑 이동 시간 지켜보고 있을게요."
                "\n\n---\n\n"
                "혹시 오늘 이동할 때 대중교통이랑 택시 중에 더 선호하는 쪽이 있나요?"
            )
        elif any(k in msg_lower for k in ("미팅", "저녁", "약속", "운동", "헬스", "일정", "몇시", "몇 시", "오늘")):
            items = []
            for idx, b in enumerate(blocks, 1):
                flex_ko = "이동" if b["flexibility"] == "TRAVEL" else ("유연" if b["flexibility"] == "SOFT" else "고정")
                items.append(
                    f"**{idx}. {b['title']}** ({flex_ko})\n"
                    f"• 시간: {b['start_time'][11:16]} ~ {b['end_time'][11:16]}\n"
                    f"• 장소: {b['location_name']}"
                )
            body = "\n\n".join(items) if items else "오늘은 등록된 일정이 비어 있어요."
            reply_text = (
                f"오늘({today[5:7]}월 {today[8:10]}일) 일정 기준으로 정리해드릴게요."
                "\n\n---\n\n"
                f"{body}"
                "\n\n---\n\n"
                "이 중에서 시간을 옮기거나, 이동 수단(택시/대중교통)을 바꿔보고 싶은 일정이 있나요?"
            )
        elif any(k in msg_lower for k in ("추가", "새 일정", "바꿔", "옮겨", "취소", "늦어", "시간")):
            reply_text = (
                "일정 조율 도와드릴게요!"
                "\n\n---\n\n"
                "정확하게 동선까지 같이 계산하려면 아래 두 가지만 알려주시면 돼요:\n"
                "1. **몇 시**로 바꾸고 싶으신지\n"
                "2. **어디서** 만나는지 (예: 천안역, 신부동 터미널)"
                "\n\n---\n\n"
                "알려주시면 바로 이동 시간이랑 뒷일정 충돌 여부까지 계산해서 보여드릴게요!"
            )
        elif msg_lower.lower() in {"ㅎㅇ", "안녕", "안녕하세요", "하이", "hi", "hello", "헬로", "반가워", "반가워요"} or any(
            msg_lower.startswith(g) for g in ("안녕", "하이", "ㅎㅇ")
        ):
            reply_text = "ㅎㅇ! 반가워요. 오늘 일정이나 궁금한 거 있으면 편하게 물어봐 주세요."
        else:
            reply_text = (
                f"말씀하신 \"{user_message}\" 내용 확인했어요. 어떤 부분부터 도와드릴까요?"
            )

        for idx in range(0, len(reply_text), 18):
            part = reply_text[idx : idx + 18]
            chunks.append(part)
            yield {"event": "token", "data": {"text": part}}
            await asyncio.sleep(0.01)

    is_place_reco = any(k in user_message for k in ("어디 갈", "어디갈", "어디서 보", "어디로 갈", "장소 추천", "추천해"))
    if is_place_reco:
        latest_route_info = None
    elif not latest_route_info:
        for te in reversed(tool_events):
            if te.get("tool") == "calculate_naver_route" and isinstance(te.get("output"), dict):
                latest_route_info = te["output"]
                break

    full_reply, question_options, phone_control_goal, input_type = _split_lambda_options("".join(chunks))
    if not input_type:
        input_type = input_mode.infer_input_type(full_reply)
    phone_use_task: dict[str, Any] | None = None
    for te in reversed(tool_events):
        if te.get("tool") != "request_phone_use":
            continue
        output = te.get("output")
        if isinstance(output, dict):
            task_obj = output.get("task")
            if isinstance(task_obj, dict) and task_obj.get("id"):
                phone_use_task = task_obj
            elif output.get("task_id"):
                phone_use_task = {
                    "id": output.get("task_id"),
                    "goal": output.get("goal") or "",
                    "source": "chat",
                    "status": output.get("status") or "PENDING",
                }
        break
    if not phone_control_goal and phone_use_task and phone_use_task.get("goal"):
        phone_control_goal = str(phone_use_task.get("goal") or "")[:400]
    if not phone_control_goal:
        phone_control_goal = _infer_phone_control(user_message, full_reply)
    if phone_control_goal and phone_use_task is None:
        try:
            phone_use_task = phone_use.request_task(phone_control_goal, source="chat")
        except ValueError:
            phone_use_task = None
    if phone_use_task is not None:
        has_phone_tool = any(
            te.get("tool") in {"phone_use", "request_phone_use"} for te in tool_events
        )
        if not has_phone_tool:
            tool_events.append(
                {
                    "tool": "phone_use",
                    "input": {"goal": phone_control_goal or phone_use_task.get("goal", "")},
                    "output": {
                        "task_id": phone_use_task.get("id", ""),
                        "status": "QUEUED",
                        "task": phone_use_task,
                    },
                    "duration_ms": 1,
                }
            )
    if not question_options and not phone_control_goal:
        question_options = _infer_haru_options(user_message, full_reply)
    if not thought:
        thought = _build_chat_thought(attached_decision, tool_events, user_message, full_reply)
    saved_content = full_reply
    if input_type == "number":
        saved_content = f"{full_reply}\nINPUT_TYPE: number"
    saved_msg = db.save_chat_message(
        role="assistant",
        content=saved_content,
        tool_events=tool_events,
        attached_decision_id=attached_decision["id"] if attached_decision else None,
        thought=thought,
    )
    yield {
        "event": "done",
        "data": {
            "message": saved_msg,
            "decision": attached_decision,
            "route_info": latest_route_info,
            "options": question_options,
            "input_type": input_type or "text",
            "thought": thought,
            "phone_control": phone_control_goal,
            "phone_use_task": phone_use_task,
        },
    }
