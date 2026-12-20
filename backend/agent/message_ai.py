"""LLM semantic parser for appointment messages and chat.

Replaces keyword/cue heuristics as the primary path: the OpenGateway model reads
the message with recent room context, current time, and schedule, then returns
a compact JSON object (intent, date/time, place + NAVER query, delay, target
schedule block, recurrence). Code only validates formats and enforces hard
safety invariants; deterministic NLU stays as the offline/mock fallback.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Any

from backend.agent import llm

LOGGER = logging.getLogger("pulseroute.message_ai")

_CACHE_TTL_SECONDS = 180.0
_CACHE_MAX_ENTRIES = 256
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

_ALLOWED_INTENTS = {
    "NEW_APPOINTMENT",
    "UPDATE_APPOINTMENT",
    "CANCEL_APPOINTMENT",
    "CONFIRM_EXISTING",
    "ACTION_REQUEST",
    "CHATTER",
    "NOISE",
}


def is_enabled() -> bool:
    """True when the live OpenGateway chat model is configured."""
    return bool(llm.is_live_llm_configured())


def clear_cache() -> None:
    _CACHE.clear()


def _cache_get(key: str) -> dict[str, Any] | None:
    entry = _CACHE.get(key)
    if not entry:
        return None
    expires_at, value = entry
    if expires_at <= time.monotonic():
        _CACHE.pop(key, None)
        return None
    return value


def _cache_put(key: str, value: dict[str, Any]) -> None:
    if len(_CACHE) >= _CACHE_MAX_ENTRIES:
        oldest = min(_CACHE, key=lambda item: _CACHE[item][0])
        _CACHE.pop(oldest, None)
    _CACHE[key] = (time.monotonic() + _CACHE_TTL_SECONDS, value)


def _cache_key(kind: str, payload: Any) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"{kind}:{digest}"


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text")
                if text is not None:
                    parts.append(str(text))
            elif item is not None:
                parts.append(str(item))
        return "".join(parts)
    return str(content or "")


def _parse_json_object(text: str) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _invoke_json(system: str, human: str) -> dict[str, Any] | None:
    if not is_enabled():
        return None
    try:
        model = llm.get_llm(streaming=False, timeout=10.0)
        response = model.invoke([("system", system), ("human", human)])
        return _parse_json_object(_content_to_text(getattr(response, "content", response)))
    except Exception as exc:  # noqa: BLE001 - fail open to deterministic fallback
        LOGGER.warning("message_ai invoke failed: %s", exc)
        return None


_SYSTEM = """너는 개인 일정 비서의 메시지 의미 분석기다. 최근 대화, 현재 시각, 시간표를 함께 보고 사용자의 메시지를 JSON으로만 해석하라.

판단 규칙:
- intent: NEW_APPOINTMENT(새 약속/만남 제안·확정), UPDATE_APPOINTMENT(시간·장소·동선 변경), CANCEL_APPOINTMENT(취소), CONFIRM_EXISTING(이미 잡힌 약속 확인/리마인드), ACTION_REQUEST(일정·장소·인간관계 등 앱 기능 요청), CHATTER(잡담·인사·감사·빈말), NOISE(의미 없음)
- 구체적인 날짜·시간·장소 단서가 전혀 없는 막연한 제안이나 빈말("언제 밥 한번 먹자ㅋㅋ", "나중에 보자")은 NEW_APPOINTMENT가 아니라 CHATTER이며 confidence는 0.4 이하로 둔다.
- directed_to_user: 이 대화가 사용자에게 향한 것인지. 단톡방에서 다른 사람에게 한 말이거나 제3자 얘기면 false.
- 날짜는 YYYY-MM-DD. 오늘/내일/요일/상대적 표현을 현재 날짜 기준으로 계산하라.
- 시작·종료 시각은 24시간 HH:MM. 명시적 오전/오후/저녁 등이 없고 문맥으로도 확정할 수 없는 맨 시간(예: "6시")이면 start_time을 비우고 ambiguous_hour=6, meridiem=""로 둔다. 문맥·현재 시각·시간표로 오전/오후가 확실하면 meridiem을 AM 또는 PM으로 채운다.
- duration_minutes: 약속 예상 길이(분). 언급/문맥이 없으면 60(저녁 식사·술자리 등은 90).
- partner_name: 약속 상대방 이름(예: "인서누나", "지언"). 메시지나 최근 대화에서 알 수 없으면 빈 문자열.
- place: 메시지나 직전 대화에서 가리키는 장소 표현(조사 제거). 예: "공주대 천안캠", "우리 학교", "그 카페".
- naver_query: 그 장소가 실제로 검색될 구체적 공식 장소명. 줄임말·두루뭉술한 표현·대명사도 최근 대화와 지역 정보를 이용해 추론하라. 예: "공주대 천안캠" → "국립공주대학교 천안캠퍼스". 장소를 특정할 수 없거나 메시지에 장소가 없으면 빈 문자열.
- delay_minutes: 늦어짐/지연/미루기로 발생한 지연 분. 없으면 null.
- target_block_id: UPDATE/CANCEL/CONFIRM 대상이 시간표 목록에서 명확히 찾아지면 그 id, 아니면 빈 문자열.
- recurrence: 반복 약속이면 {"kind":"weekly|biweekly|monthly","count":4}, 아니면 null.
- confidence: 0.0~1.0. 확실하지 않으면 낮춰라.
- 응답은 JSON 객체 하나만. 설명 금지.

출력 형식:
{
  "intent": "NEW_APPOINTMENT",
  "directed_to_user": true,
  "date": "YYYY-MM-DD",
  "start_time": "HH:MM",
  "end_time": "",
  "ambiguous_hour": null,
  "meridiem": "",
  "duration_minutes": 60,
  "partner_name": "",
  "place": "",
  "naver_query": "",
  "delay_minutes": null,
  "target_block_id": "",
  "recurrence": null,
  "confidence": 0.0
}"""


def _valid_date(value: Any) -> str:
    raw = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return raw
    return ""


def _valid_time(value: Any) -> str:
    raw = str(value or "").strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if not match:
        return ""
    hour, minute = int(match.group(1)), int(match.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f"{hour:02d}:{minute:02d}"
    return ""


def _valid_int(value: Any, low: int, high: int) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if low <= number <= high:
        return number
    return None


def analyze_message(
    text: str,
    *,
    context: str = "",
    today: str = "",
    now: str = "",
    schedule: list[dict[str, Any]] | None = None,
    near_label: str = "",
) -> dict[str, Any] | None:
    """Return structured semantic analysis of a Korean message, or ``None``."""
    raw = str(text or "").strip()
    if not raw or not is_enabled():
        return None
    schedule_rows = []
    for block in (schedule or [])[:30]:
        if not isinstance(block, dict):
            continue
        schedule_rows.append(
            {
                "id": str(block.get("id") or ""),
                "date": str(block.get("date") or ""),
                "title": str(block.get("title") or "")[:80],
                "start": str(block.get("start_time") or "")[11:16],
                "end": str(block.get("end_time") or "")[11:16],
                "flexibility": str(block.get("flexibility") or ""),
                "location": str(block.get("location_name") or "")[:80],
                "status": str(block.get("status") or ""),
            }
        )
    cache_key = _cache_key(
        "analyze",
        {
            "text": raw[:1500],
            "context": str(context or "")[:1500],
            "today": today,
            "now": now,
            "schedule": schedule_rows,
            "near": near_label,
        },
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        return dict(cached)
    human = (
        f"오늘: {today or '알 수 없음'} / 현재 시각: {now or '알 수 없음'}\n"
        f"현재 위치/지역: {near_label or '알 수 없음'}\n"
        f"최근 대화:\n{str(context or '')[:1500] or '(없음)'}\n\n"
        f"시간표:\n{json.dumps(schedule_rows, ensure_ascii=False) if schedule_rows else '(비어 있음)'}\n\n"
        f"분석할 메시지:\n{raw[:1500]}"
    )
    parsed = _invoke_json(_SYSTEM, human)
    if parsed is None:
        return None
    intent = str(parsed.get("intent") or "").strip().upper()
    if intent not in _ALLOWED_INTENTS:
        intent = ""
    meridiem = str(parsed.get("meridiem") or "").strip().upper()
    if meridiem not in {"AM", "PM"}:
        meridiem = ""
    recurrence_raw = parsed.get("recurrence")
    recurrence: dict[str, Any] | None = None
    if isinstance(recurrence_raw, dict):
        kind = str(recurrence_raw.get("kind") or "").strip().lower()
        if kind in {"weekly", "biweekly", "monthly"}:
            count = _valid_int(recurrence_raw.get("count"), 1, 12) or (
                4 if kind in {"weekly", "biweekly"} else 3
            )
            recurrence = {"kind": kind, "count": count}
    try:
        confidence = float(parsed.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    result = {
        "intent": intent,
        "directed_to_user": bool(parsed.get("directed_to_user", True)),
        "date": _valid_date(parsed.get("date")),
        "start_time": _valid_time(parsed.get("start_time")),
        "end_time": _valid_time(parsed.get("end_time")),
        "ambiguous_hour": _valid_int(parsed.get("ambiguous_hour"), 1, 12),
        "meridiem": meridiem,
        "duration_minutes": _valid_int(parsed.get("duration_minutes"), 15, 240),
        "partner_name": str(parsed.get("partner_name") or "").strip()[:80],
        "place": str(parsed.get("place") or "").strip()[:120],
        "naver_query": str(parsed.get("naver_query") or "").strip()[:160],
        "delay_minutes": _valid_int(parsed.get("delay_minutes"), 1, 1440),
        "target_block_id": str(parsed.get("target_block_id") or "").strip()[:80],
        "recurrence": recurrence,
        "confidence": max(0.0, min(1.0, confidence)),
    }
    _cache_put(cache_key, result)
    return dict(result)
