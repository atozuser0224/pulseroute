"""LLM-driven adaptive onboarding interviewer.

The onboarding chat is no longer a fixed field form.  Each answer is analyzed
for durable facts (stored in ``user_memories``), and the OpenGateway model
generates the single next follow-up question, chaining from what the user just
said until dozens of useful personal-context facts have been collected.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from backend.agent import llm
from backend.agent.input_mode import infer_input_type

LOGGER = logging.getLogger("pulseroute.onboarding_ai")

_ALLOWED_PERSONA_KEYS = ("name", "age", "gender", "school", "major", "home_area")
_ALLOWED_CATEGORIES = {"신상", "선호", "루틴", "인맥", "기타"}


def is_enabled() -> bool:
    """True when the live OpenGateway chat model is configured."""
    return bool(llm.is_live_llm_configured())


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
        model = llm.get_llm(streaming=False, timeout=14.0)
        response = model.invoke([("system", system), ("human", human)])
        return _parse_json_object(_content_to_text(getattr(response, "content", response)))
    except Exception as exc:  # noqa: BLE001 - fail open to deterministic fallback
        LOGGER.warning("onboarding_ai invoke failed: %s", exc)
        return None


_SYSTEM = """너는 개인 일정 비서 '하루'다. 사용자와 첫 온보딩 대화를 하며 일정과 이동 경로 계산에 꼭 필요한 최소한의 기본 정보만 간단히 확인한다.

확인할 핵심 항목(아직 모르는 항목만 순서대로, 최대 4턴 안에 끝낸다):
1. 호칭/이름 (name)
2. 다니는 학교·캠퍼스 또는 직장 (school) — 캠퍼스 위치로 이동 시간을 계산하기 위함
3. 주로 출발하는 동네 (home_area) — 출발지 동선 계산용
4. 주로 이용하는 이동 수단 (preferred_transport: 대중교통 vs 택시·자차)

절대 묻지 말아야 할 것:
- 가족, 연인, 친구 등 사적인 인간관계
- 생일, 기념일, 성별, 나이, 건강, 취미, 좋아하는 음식/카페, 주말 패턴, 고민/관심사 등 일정·동선과 직접 관련 없는 사생활 질문은 절대 하지 마라.

규칙:
- 반드시 정중하고 자연스러운 해요체로만 질문하라. 반말 금지.
- 사용자가 실제로 말한 사실만 추출하라. 추측해서 지어내지 마라.
- 한 답변에서 여러 사실을 말했으면 facts에 모두 나눠 담아라.
- 이미 [기존 기억]에 있는 내용은 다시 넣지 마라. 값이 바뀌거나 정정된 경우 replaces_id에 그 기억의 id를 넣어라.
- persona_updates에는 확실히 확인된 값(name, school, home_area 등)만 넣어라.
- preferred_transport는 주 이동수단이 명확할 때만: 대중교통·버스·지하철 → "TRANSIT", 택시·자차·운전 → "TAXI_ALLOWED".
- next_question은 아직 비어 있는 핵심 항목 중 **딱 하나**만 부드럽게 물어라.
- 한 번에 딱 한 가지만 묻는다. 인사·감탄사·설명을 길게 넣지 말고 질문 문장만 써라. 물음표는 하나만.
- 핵심 항목(이름, 학교/직장, 출발 동네, 주 이동 수단)이 모두 채워졌거나 현재 턴이 4에 도달하면 done=true로 하고 next_question을 비워라.
- 사용자가 "그만", "그만하기", "나중에 할게요", "됐어" 등 온보딩 중단 의사를 보이면 stop=true, next_question="".
- input_type: 숫자 하나만 답하면 되는 질문이면 "number", 그 외에는 "text".
- options에는 짧은 답 후보를 0~3개(예: 이동 수단 질문일 때 ["대중교통", "택시 · 자차"]).
- 응답은 JSON 객체 하나만. 설명 금지.

출력 형식:
{
  "persona_updates": {"name":"","age":"","gender":"","school":"","major":"","home_area":""},
  "preferred_transport": "",
  "facts": [{"category":"신상|선호|루틴|인맥|기타","fact":"사용자에 대한 구체적 사실","replaces_id":""}],
  "next_question": "",
  "input_type": "text",
  "options": [],
  "done": false,
  "stop": false
}"""


def _clean_facts(raw_facts: Any) -> list[dict[str, str]]:
    if not isinstance(raw_facts, list):
        return []
    facts: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_facts[:12]:
        if not isinstance(item, dict):
            continue
        fact = str(item.get("fact") or "").strip()
        if not fact:
            continue
        fact = re.sub(r"\s+", " ", fact)[:220]
        if fact in seen:
            continue
        seen.add(fact)
        category = str(item.get("category") or "기타").strip()
        if category not in _ALLOWED_CATEGORIES:
            category = "기타"
        replaces_id = str(item.get("replaces_id") or "").strip()[:80]
        facts.append({"category": category, "fact": fact, "replaces_id": replaces_id})
    return facts


def _clean_persona_updates(raw_updates: Any) -> dict[str, str]:
    if not isinstance(raw_updates, dict):
        return {}
    updates: dict[str, str] = {}
    for key in _ALLOWED_PERSONA_KEYS:
        value = raw_updates.get(key)
        if value is None:
            continue
        text = re.sub(r"\s+", " ", str(value)).strip()[:120]
        if text:
            updates[key] = text
    return updates


def analyze_onboarding_answer(
    text: str,
    *,
    last_question: str,
    persona: dict[str, Any],
    memories: list[dict[str, Any]],
    history: list[dict[str, Any]],
    facts_count: int,
    target_facts: int,
    turn: int,
) -> dict[str, Any] | None:
    """Extract facts/persona updates and produce one follow-up question, or ``None``."""
    raw = str(text or "").strip()
    if not raw or not is_enabled():
        return None

    known_persona = {
        key: str(persona.get(key) or "")
        for key in _ALLOWED_PERSONA_KEYS
        if str(persona.get(key) or "").strip()
    }
    memory_lines: list[str] = []
    for item in (memories or [])[:120]:
        if not isinstance(item, dict):
            continue
        memory_lines.append(
            f"- ({item.get('id', '')}) [{item.get('category', '기타')}] {str(item.get('fact', ''))[:220]}"
        )
    history_lines: list[str] = []
    for row in (history or [])[-10:]:
        if not isinstance(row, dict):
            continue
        role = str(row.get("role") or "")
        content = str(row.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            compact_content = re.sub(r"\s+", " ", content)[:300]
            history_lines.append(f"{role}: {compact_content}")

    human = (
        f"현재 턴: {turn + 1}\n"
        f"모아진 사실 수: {facts_count} / 목표 {target_facts}\n"
        f"직전 질문: {str(last_question or '')[:500] or '(첫 질문)'}\n"
        f"알려진 프로필: {json.dumps(known_persona, ensure_ascii=False)}\n"
        f"기존 기억 목록:\n{chr(10).join(memory_lines) or '(없음)'}\n\n"
        f"최근 대화:\n{chr(10).join(history_lines) or '(없음)'}\n\n"
        f"사용자 답변:\n{raw[:1500]}"
    )
    parsed = _invoke_json(_SYSTEM, human)
    if parsed is None:
        return None

    transport = str(parsed.get("preferred_transport") or "").strip().upper()
    if transport not in {"TRANSIT", "TAXI_ALLOWED"}:
        transport = ""

    options_raw = parsed.get("options")
    options: list[str] = []
    if isinstance(options_raw, list):
        for opt in options_raw[:3]:
            text_opt = str(opt or "").strip()[:40]
            if text_opt:
                options.append(text_opt)

    next_question = re.sub(r"\s+", " ", str(parsed.get("next_question") or "")).strip()[:320]
    declared_type = str(parsed.get("input_type") or "").strip().lower()
    if declared_type in {"number", "text"}:
        input_type = declared_type
    else:
        input_type = infer_input_type(next_question)
    if not next_question:
        input_type = "text"
    return {
        "persona_updates": _clean_persona_updates(parsed.get("persona_updates")),
        "preferred_transport": transport,
        "facts": _clean_facts(parsed.get("facts")),
        "next_question": next_question,
        "input_type": input_type,
        "options": options,
        "done": bool(parsed.get("done")),
        "stop": bool(parsed.get("stop")),
    }
