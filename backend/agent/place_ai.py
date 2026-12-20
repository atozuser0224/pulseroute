"""LLM-backed place extraction and NAVER Map candidate selection.

Regexes only cover the phrasing patterns they were written for. Real messages
use shorthand, typos, pronouns and context ("공주대 천안캠", "우리 학교",
"그 카페"). The OpenGateway chat model extracts the place the user meant and
turns it into a real NAVER Map search query; code still enforces that only
places actually returned by NAVER Map can be saved.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Any

from backend.agent import llm

LOGGER = logging.getLogger("pulseroute.place_ai")

_CACHE_TTL_SECONDS = 300.0
_CACHE_MAX_ENTRIES = 256
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def is_enabled() -> bool:
    """True when a live OpenGateway/DeepSeek chat model is configured."""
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
        model = llm.get_llm(streaming=False, timeout=6.0)
        response = model.invoke([("system", system), ("human", human)])
        parsed = _parse_json_object(_content_to_text(getattr(response, "content", response)))
    except Exception as exc:  # noqa: BLE001 - LLM failures must fail open
        LOGGER.warning("place_ai invoke failed: %s", exc)
        return None
    return parsed


_EXTRACT_SYSTEM = """너는 사용자의 모바일 알림/채팅에서 약속 장소를 판별하는 장소 추출기다.

규칙:
- 메시지에 약속/만남 장소 후보가 있으면 has_place=true, 없으면 false.
- 사용자가 줄임말·오타·두루뭉술한 표현으로 말해도(예: "공주대 천안캠", "우리 학교", "그 카페") 맥락과 상식으로 실제 NAVER 지도에 등록된 공식 장소명을 추론해서 naver_query에 적어라.
- place에는 메시지에서 가리키는 장소 표현을 적되, 문장 조사(에서/로/에)는 떼어라.
- 날짜·시간·사람 이름·일정 제목은 장소가 아니다.
- 장소 의도가 있지만 특정할 수 없으면 has_place=false 또는 confidence를 낮춰라.
- 응답은 JSON 객체 하나만. 설명 문장 금지.

출력 형식:
{"has_place": true, "place": "...", "naver_query": "...", "confidence": 0.0}"""


def extract_place_info(
    text: str,
    *,
    context: str = "",
    near_label: str = "",
) -> dict[str, Any] | None:
    """Extract ``has_place``, the user's place phrase, and a NAVER search query."""
    raw = str(text or "").strip()
    if not raw or not is_enabled():
        return None
    cache_key = _cache_key(
        "extract",
        {"text": raw[:1500], "context": str(context or "")[:1500], "near": near_label},
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        return dict(cached)
    human = (
        f"현재 위치/지역: {near_label or '알 수 없음'}\n"
        f"최근 대화:\n{str(context or '')[:1500] or '(없음)'}\n\n"
        f"현재 메시지:\n{raw[:1500]}"
    )
    parsed = _invoke_json(_EXTRACT_SYSTEM, human)
    if parsed is None:
        return None
    try:
        confidence = float(parsed.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    result = {
        "has_place": bool(parsed.get("has_place"))
        and bool(str(parsed.get("place") or "").strip()),
        "place": str(parsed.get("place") or "").strip()[:120],
        "naver_query": str(parsed.get("naver_query") or "").strip()[:160],
        "confidence": max(0.0, min(1.0, confidence)),
    }
    _cache_put(cache_key, result)
    return dict(result)


def rewrite_naver_query(
    phrase: str,
    *,
    context: str = "",
    near_label: str = "",
) -> str:
    """Turn a vague place phrase into a concrete NAVER Map search query."""
    info = extract_place_info(
        phrase,
        context=context,
        near_label=near_label,
    )
    if not info:
        return ""
    return str(info.get("naver_query") or "").strip()


_PICK_SYSTEM = """너는 NAVER 지도 검색 결과 중에서 사용자가 말한 장소에 가장 맞는 실제 장소를 고르는 판단기다.

규칙:
- 후보는 NAVER 지도에 실제로 등록된 장소들이다. 후보 밖의 장소를 만들지 마라.
- 사용자가 줄임말·두루뭉술하게 말했어도 후보 중 의도에 가장 맞는 곳을 고른다. 예: "공주대 천안캠" → "국립공주대학교 천안캠퍼스" 본관/캠퍼스, 부속 건물이나 점포가 아님.
- 정말 맞는 후보가 없으면 index=-1.
- 응답은 JSON 객체 하나만: {"index": 0, "confidence": 0.0}"""


def pick_candidate(
    phrase: str,
    *,
    query: str = "",
    candidates: list[dict[str, Any]],
    near_label: str = "",
) -> dict[str, Any] | None:
    """Choose the candidate index that best matches the user's phrase."""
    if not candidates or not is_enabled():
        return None
    top = candidates[:8]
    compact = [
        {
            "index": idx,
            "name": str(item.get("name") or "")[:120],
            "address": str(item.get("address") or item.get("roadAddress") or "")[:160],
            "category": str(item.get("category") or "")[:80],
        }
        for idx, item in enumerate(top)
    ]
    cache_key = _cache_key("pick", {"phrase": phrase, "query": query, "candidates": compact})
    cached = _cache_get(cache_key)
    if cached is not None:
        return dict(cached)
    human = (
        f"사용자가 말한 장소: {phrase}\n"
        f"검색어: {query or phrase}\n"
        f"지역: {near_label or '알 수 없음'}\n"
        f"NAVER 지도 후보:\n{json.dumps(compact, ensure_ascii=False)}"
    )
    parsed = _invoke_json(_PICK_SYSTEM, human)
    if parsed is None:
        return None
    raw_index = parsed.get("index")
    if isinstance(raw_index, bool) or not isinstance(raw_index, (int, str)):
        return None
    try:
        index = int(raw_index)
    except (TypeError, ValueError):
        return None
    if index < 0 or index >= len(top):
        return {"index": -1, "confidence": 0.0}
    try:
        confidence = float(parsed.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    result = {"index": index, "confidence": max(0.0, min(1.0, confidence))}
    _cache_put(cache_key, result)
    return dict(result)
