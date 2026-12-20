"""Adaptive conversational onboarding: follow-up chains collect dozens of facts.

The first-run interview is not a fixed form.  The OpenGateway model reads each
answer, extracts every durable fact it contains into ``user_memories``, updates
core persona fields, and asks the single most useful follow-up question that
chains from what the user just said.  The flow keeps going until roughly 30
facts are collected (or the user stops), so later chat/RAG/people features have
rich personal context.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from backend import db
from backend.agent import onboarding_ai
from backend.agent.input_mode import infer_input_type, normalize_input_type

LOGGER = logging.getLogger("pulseroute.onboarding")

TARGET_FACTS = 10
MAX_TURNS = 4
FIRST_QUESTION = (
    "반가워요, 하루예요! 일정과 동선을 맞춰드리기 위해 꼭 필요한 몇 가지만 여쭤볼게요. "
    "먼저 뭐라고 불러드리면 좋을까요?"
)
FIRST_OPTIONS = ["나중에 할게요"]

_PERSONA_FIELDS = ("name", "school", "major", "age", "home_area", "memo")
_COUNTED_PERSONA_FIELDS = ("name", "school", "major", "age", "home_area", "memo")

_STOP_PHRASES = (
    "나중에 할게요",
    "나중에 할께",
    "나중에 할래",
    "그만할게",
    "그만할래",
    "온보딩 그만",
    "그만",
    "그만하기",
    "됐어요",
    "충분해",
    "중단할게",
)
_SKIP_PHRASES = ("건너뛰", "스킵", "넘어가", "몰라", "모르겠", "생각 안 나", "딱히")

_FALLBACK_QUESTIONS = (
    "어느 학교나 직장에 다니시나요? 캠퍼스까지 알려주시면 동선 계산이 더 정확해져요.",
    "주로 어느 동네에서 출발하시나요?",
    "평소에 대중교통과 택시·자차 중 어떤 이동 수단을 주로 이용하시나요?",
)


def _latest_history(limit: int = 8) -> list[dict[str, Any]]:
    rows = db.get_chat_messages(limit=200)
    return rows[-limit:]


def _turns(persona: dict[str, Any]) -> int:
    try:
        return max(0, int(str(persona.get("onboarding_turns") or "0").strip() or "0"))
    except (TypeError, ValueError):
        return 0


def _memory_rows(limit: int = 150) -> list[dict[str, Any]]:
    return db.get_user_memories(limit=limit)


def _fact_count(persona: dict[str, Any] | None = None) -> int:
    p = persona if persona is not None else db.get_user_persona()
    memory_count = len(db.get_user_memories(limit=500))
    persona_count = sum(1 for key in _COUNTED_PERSONA_FIELDS if str(p.get(key) or "").strip())
    return memory_count + persona_count


def has_profile_data(persona: dict[str, Any] | None = None) -> bool:
    p = persona if persona is not None else db.get_user_persona()
    return any(str(p.get(key) or "").strip() for key in _PERSONA_FIELDS)


def needs_onboarding(persona: dict[str, Any] | None = None) -> bool:
    p = persona if persona is not None else db.get_user_persona()
    if str(p.get("onboarding_done") or "") == "1":
        return False
    if str(p.get("onboarding_started") or "") == "1":
        return True
    # Existing users who saved profile data before conversational onboarding
    # must not be interrupted by the new first-run flow.
    return not has_profile_data(p)


def is_active(persona: dict[str, Any] | None = None) -> bool:
    p = persona if persona is not None else db.get_user_persona()
    return (
        str(p.get("onboarding_started") or "") == "1"
        and str(p.get("onboarding_done") or "") != "1"
    )


def _strip_options_line(text: str) -> str:
    lines = [line for line in str(text or "").splitlines() if not line.strip().upper().startswith("OPTIONS:")]
    return "\n".join(lines).strip()


def _message_input_type(message: dict[str, Any] | None) -> str:
    if not isinstance(message, dict):
        return "text"
    for event in message.get("tool_events") or []:
        if not isinstance(event, dict) or event.get("tool") != "onboarding":
            continue
        out = event.get("output")
        if isinstance(out, dict) and out.get("input_type"):
            return normalize_input_type(out.get("input_type"))
    return "text"


def _parse_options(text: str) -> list[str]:
    options: list[str] = []
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith("OPTIONS:"):
            continue
        for part in stripped.split(":", 1)[1].split("|"):
            opt = part.strip()
            if opt and len(options) < 3:
                options.append(opt)
    return options


def _last_question_text() -> str:
    for row in reversed(_latest_history(8)):
        if row.get("role") == "assistant":
            content = _strip_options_line(str(row.get("content") or ""))
            if content:
                return content
    return FIRST_QUESTION


def public_status(persona: dict[str, Any] | None = None) -> dict[str, Any]:
    p = persona if persona is not None else db.get_user_persona()
    active = is_active(p)
    needed = needs_onboarding(p)
    fact_count = _fact_count(p)
    question = _last_question_text() if active else (FIRST_QUESTION if needed else "")
    return {
        "needed": bool(needed),
        "started": bool(active),
        "done": bool(not needed and not active),
        "next_field": "adaptive" if (active or needed) else "",
        "question": question,
        "facts_collected": fact_count,
        "target_facts": TARGET_FACTS,
        "turn": _turns(p),
    }


def _format_message(text: str, options: list[str] | None) -> str:
    clean = str(text or "").strip()
    opts = [str(o).strip() for o in (options or []) if str(o).strip()]
    if opts:
        clean += "\nOPTIONS: " + " | ".join(opts[:3])
    return clean


def _save_assistant(
    text: str,
    options: list[str] | None = None,
    *,
    done: bool = False,
    turn: int = 0,
    facts_added: int = 0,
    input_type: str = "text",
) -> dict[str, Any]:
    events = [
        {
            "tool": "onboarding",
            "input": {"mode": "adaptive"},
            "output": {
                "done": bool(done),
                "turn": turn,
                "facts_added": facts_added,
                "input_type": normalize_input_type(input_type),
            },
        }
    ]
    return db.save_chat_message(
        role="assistant",
        content=_format_message(text, options),
        tool_events=events,
    )


def _clean_persona_value(value: Any, *, field: str) -> str:
    raw = str(value or "").strip().strip("\"'“”‘’")
    raw = re.sub(r"\s+", " ", raw)
    if field == "age":
        digits = re.sub(r"\D", "", raw)
        if digits:
            raw = digits[:3]
    return raw[:160]


def _normalize_transport(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    upper = raw.upper()
    if upper in {"TRANSIT", "TAXI_ALLOWED"}:
        return upper
    lowered = raw.lower()
    if any(key in lowered for key in ("대중교통", "버스", "지하철", "전철", "기차", "도보", "걸어", "transit")):
        return "TRANSIT"
    if any(key in lowered for key in ("택시", "자차", "자가용", "운전", "드라이브", "taxi")):
        return "TAXI_ALLOWED"
    return ""


def _is_stop_request(text: str) -> bool:
    compact = re.sub(r"\s+", "", str(text or ""))
    if not compact:
        return False
    if compact in {
        "그만",
        "그만하기",
        "그만할게",
        "그만할래",
        "그만해",
        "나중에",
        "나중에할게요",
        "나중에할게",
        "충분해",
        "이제됐어",
        "됐어",
    }:
        return True
    return any(key in compact for key in ("그만물어", "질문그만", "온보딩그만", "그만하자"))


def _fallback_question(turn: int) -> str:
    if 0 <= turn < len(_FALLBACK_QUESTIONS):
        return _FALLBACK_QUESTIONS[turn]
    return "그 밖에 일정이나 이동에서 꼭 기억해야 할 점이 있을까요?"


def _fallback_analyze(
    text: str,
    *,
    turn: int,
    persona: dict[str, Any],
    facts_count: int,
) -> dict[str, Any]:
    raw = str(text or "").strip()
    if not raw:
        return {
            "persona_updates": {},
            "preferred_transport": "",
            "facts": [],
            "next_question": _fallback_question(turn),
            "options": [],
            "done": False,
            "stop": False,
        }
    if any(phrase in raw for phrase in _STOP_PHRASES):
        return {
            "persona_updates": {},
            "preferred_transport": "",
            "facts": [],
            "next_question": "",
            "options": [],
            "done": True,
            "stop": True,
        }
    persona_updates: dict[str, str] = {}
    if turn == 0 and not str(persona.get("name") or "").strip():
        name = re.sub(r"^(저는|나는|내 이름은|이름은)\s*", "", raw.strip(" .!?~"))
        name = re.sub(r"(이라고 해|라고 해|입니다|이에요|예요|이야)$", "", name).strip()
        if name and len(name) <= 30:
            persona_updates["name"] = name
    skip = any(phrase in raw for phrase in _SKIP_PHRASES)
    facts: list[dict[str, str]] = []
    if not skip:
        facts.append({"category": "기타", "fact": raw[:220], "replaces_id": ""})
    next_turn = turn + 1
    done = (facts_count + len(facts) >= TARGET_FACTS) or (next_turn >= MAX_TURNS)
    return {
        "persona_updates": persona_updates,
        "preferred_transport": "",
        "facts": facts,
        "next_question": "" if done else _fallback_question(next_turn),
        "options": [],
        "done": done,
        "stop": False,
    }


def start_prompt(*, force: bool = False) -> dict[str, Any]:
    """Create the first onboarding question once (idempotent)."""
    persona = db.get_user_persona()
    if not force:
        if str(persona.get("onboarding_done") or "") == "1":
            return {
                "started": False,
                "done": True,
                "created": False,
                "next_field": "",
                "question_text": "",
                "options": [],
                "message": None,
            }
        if not needs_onboarding(persona) and not is_active(persona):
            return {
                "started": False,
                "done": True,
                "created": False,
                "next_field": "",
                "question_text": "",
                "options": [],
                "message": None,
            }

    if not is_active(persona):
        persona = db.save_user_persona(
            {
                "onboarding_started": "1",
                "onboarding_done": "0",
                "onboarding_turns": "0",
            }
        )

    last = None
    for row in reversed(_latest_history(8)):
        if row.get("role") == "assistant":
            last = row
            break
    has_onboarding_marker = False
    if last:
        for event in last.get("tool_events") or []:
            if isinstance(event, dict) and event.get("tool") == "onboarding":
                has_onboarding_marker = True
                break
    if last and has_onboarding_marker:
        content = str(last.get("content") or "")
        question_text = _strip_options_line(content)
        options = _parse_options(content)
        return {
            "started": True,
            "done": False,
            "created": False,
            "next_field": "adaptive",
            "question_text": question_text,
            "options": options,
            "input_type": _message_input_type(last),
            "message": last,
            "persona": persona,
        }

    message = _save_assistant(
        FIRST_QUESTION, FIRST_OPTIONS, done=False, turn=0, facts_added=0, input_type="text"
    )
    return {
        "started": True,
        "done": False,
        "created": True,
        "next_field": "adaptive",
        "question_text": FIRST_QUESTION,
        "options": list(FIRST_OPTIONS),
        "input_type": "text",
        "message": message,
        "persona": persona,
    }


def _completion_reply(persona: dict[str, Any], fact_count: int) -> str:
    core = [
        str(persona.get("school") or "").strip(),
        str(persona.get("major") or "").strip(),
        f"{str(persona.get('age') or '').strip()}세" if str(persona.get("age") or "").strip() else "",
        str(persona.get("home_area") or "").strip(),
    ]
    core_text = " · ".join(part for part in core if part)
    if core_text:
        return (
            f"좋아요, 기본 정보를 바탕으로 {fact_count}가지 기억을 쌓았어요. "
            f"{core_text} 기준으로 일정과 동선을 챙겨드릴게요. 다른 도움이 필요하면 편하게 말해주세요."
        )
    return (
        f"좋아요, 기본 정보를 바탕으로 {fact_count}가지 기억을 쌓았어요. "
        "이제 일정이나 약속을 편하게 말씀해 주세요."
    )


def _acknowledge(persona_updates: dict[str, str], facts_added: int, transport: str) -> str:
    if persona_updates.get("name"):
        return "반가워요."
    if facts_added > 0:
        return f"좋아요, {facts_added}가지 기억해둘게요."
    if persona_updates or transport:
        return "좋아요, 기억해둘게요."
    return ""


def handle_answer(user_message: str) -> dict[str, Any] | None:
    """Analyze one answer, save extracted facts/persona data, and ask the next question."""
    persona = db.get_user_persona()
    if not is_active(persona):
        return None

    if _is_stop_request(user_message):
        saved = db.save_user_persona(
            {"onboarding_done": "1", "onboarding_started": "0"}
        )
        reply = "좋아요, 여기까지 기억해둘게요. 나중에 더 알려주면 이어서 기억할게요. 다른 도움이 필요하면 편하게 말해주세요."
        message = _save_assistant(reply, done=True, turn=_turns(persona), facts_added=0)
        return {
            "plain_reply": reply,
            "options": [],
            "next_field": "",
            "input_type": "text",
            "done": True,
            "persona": saved,
            "message": message,
            "facts_added": 0,
            "facts_collected": _fact_count(saved),
        }

    turn = _turns(persona)
    last_question = _last_question_text()
    history = _latest_history(12)
    memories = _memory_rows(150)
    facts_before = _fact_count(persona)

    ai_result = onboarding_ai.analyze_onboarding_answer(
        user_message,
        last_question=last_question,
        persona=persona,
        memories=memories,
        history=history,
        facts_count=facts_before,
        target_facts=TARGET_FACTS,
        turn=turn,
    )
    if ai_result is None:
        parsed = _fallback_analyze(
            user_message,
            turn=turn,
            persona=persona,
            facts_count=facts_before,
        )
    else:
        parsed = ai_result
        if (
            not parsed.get("facts")
            and not parsed.get("persona_updates")
            and not parsed.get("next_question")
            and not parsed.get("stop")
        ):
            parsed = _fallback_analyze(
                user_message,
                turn=turn,
                persona=persona,
                facts_count=facts_before,
            )

    raw_updates = parsed.get("persona_updates") if isinstance(parsed.get("persona_updates"), dict) else {}
    updates: dict[str, str] = {}
    for key in ("name", "age", "gender", "school", "major", "home_area"):
        value = _clean_persona_value(raw_updates.get(key), field=key)
        if value:
            updates[key] = value
    transport = _normalize_transport(parsed.get("preferred_transport"))

    facts_added = 0
    raw_facts = parsed.get("facts")
    fact_items: list[Any] = raw_facts if isinstance(raw_facts, list) else []
    for item in fact_items[:12]:
        if not isinstance(item, dict):
            continue
        fact = re.sub(r"\s+", " ", str(item.get("fact") or "")).strip()[:220]
        if not fact:
            continue
        category = str(item.get("category") or "기타").strip() or "기타"
        replaces_id = str(item.get("replaces_id") or "").strip()
        try:
            db.upsert_user_memory(
                category=category,
                fact=fact,
                source="onboarding",
                replaces_id=replaces_id,
            )
            facts_added += 1
        except Exception as exc:  # noqa: BLE001 - malformed model output must not break onboarding
            LOGGER.warning("onboarding fact save failed: %s", exc)

    updates["onboarding_turns"] = str(turn + 1)
    saved = db.save_user_persona(updates)
    if transport:
        db.update_active_profile_transport(transport)
    fact_count_after = _fact_count(saved)

    stop = bool(parsed.get("stop"))
    if stop:
        saved = db.save_user_persona(
            {"onboarding_done": "1", "onboarding_started": "0", "onboarding_turns": str(turn + 1)}
        )
        reply = "좋아요, 여기까지 기억해둘게요. 나중에 더 알려주면 이어서 기억할게요. 다른 도움이 필요하면 편하게 말해주세요."
        message = _save_assistant(reply, done=True, turn=turn + 1, facts_added=facts_added)
        return {
            "plain_reply": reply,
            "options": [],
            "next_field": "",
            "input_type": "text",
            "done": True,
            "persona": saved,
            "message": message,
            "facts_added": facts_added,
            "facts_collected": fact_count_after,
        }

    next_turn = turn + 1
    reached_target = fact_count_after >= TARGET_FACTS
    reached_cap = next_turn >= MAX_TURNS
    ai_done = bool(parsed.get("done"))
    next_question = re.sub(r"\s+", " ", str(parsed.get("next_question") or "")).strip()[:320]
    options_raw = parsed.get("options")
    option_items: list[Any] = options_raw if isinstance(options_raw, list) else []
    options: list[str] = []
    for option in option_items[:3]:
        opt = str(option or "").strip()[:40]
        if opt:
            options.append(opt)

    if reached_target or reached_cap or ai_done:
        saved = db.save_user_persona(
            {"onboarding_done": "1", "onboarding_started": "0", "onboarding_turns": str(next_turn)}
        )
        reply = _completion_reply(saved, fact_count_after)
        message = _save_assistant(reply, done=True, turn=next_turn, facts_added=facts_added)
        return {
            "plain_reply": reply,
            "options": [],
            "next_field": "",
            "input_type": "text",
            "done": True,
            "persona": saved,
            "message": message,
            "facts_added": facts_added,
            "facts_collected": fact_count_after,
        }

    if not next_question:
        next_question = _fallback_question(next_turn)
        options = []
    if "그만하기" not in options and len(options) < 4:
        options.append("그만하기")

    input_type = normalize_input_type(parsed.get("input_type") or infer_input_type(next_question))
    ack = _acknowledge(updates, facts_added, transport)
    reply = f"{ack} {next_question}".strip()
    message = _save_assistant(
        reply,
        options,
        done=False,
        turn=next_turn,
        facts_added=facts_added,
        input_type=input_type,
    )
    return {
        "plain_reply": reply,
        "options": options,
        "next_field": "adaptive",
        "input_type": input_type,
        "done": False,
        "persona": saved,
        "message": message,
        "facts_added": facts_added,
        "facts_collected": fact_count_after,
    }
