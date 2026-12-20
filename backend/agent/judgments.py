"""Domain judgments backed by OpenGateway's typed decision model.

Instead of hard-coding keyword/regex rules for intent, noise, relationship or
change risk, these helpers ask ``sionic-ai/decider-4b`` a small batch of
``noul``/``choice``/``score`` questions about a compact state.  The returned
probabilities are consumed by explicit thresholds in the caller.

Guidelines follow OpenGateway's Decisions docs:
- the model judges; code computes, extracts, and enforces hard safety invariants;
- questions describe properties of the state, not keywords;
- every helper is fail-open and returns ``None`` when the model is disabled or
  unavailable so existing deterministic fallbacks keep working offline.
"""

from __future__ import annotations

from typing import Any

from backend.agent import decision_model
from backend.agent.decision_model import DecisionResult

NOISE_INTENTS = frozenset({"CHATTER", "SERVICE", "NOISE"})
PLAN_INTENTS = frozenset(
    {
        "NEW_APPOINTMENT",
        "UPDATE_APPOINTMENT",
        "CANCEL_APPOINTMENT",
        "PLAN_INCOMPLETE",
        "CONFIRM_EXISTING",
    }
)

# Explicit thresholds (named here so every caller uses the same scale).
SILENT_INTENT_MIN_PROB = 0.60
SILENT_DIRECTED_MAX_PROB = 0.45
PLAN_INTENT_MIN_PROB = 0.55
MERIDIEM_MIN_PROB = 0.70
AUTO_SAFE_MIN_PROB = 0.80
AUTO_REVERSIBLE_MIN_PROB = 0.60
EVENT_ACTION_MIN_PROB = 0.70

_RELATIONSHIP_LABELS: dict[str, str] = {
    "family": "가족",
    "partner": "연인·배우자",
    "friend": "친구",
    "coworker": "직장·동료",
    "school": "학교·동아리",
    "group": "모임·단체",
    "service": "서비스·공지",
    "unknown": "미분류",
}

_RELATIONSHIP_CRITERIA: dict[str, str | None] = {
    "family": "Family members or relatives such as parents, siblings, grandparents, or in-laws",
    "partner": "Romantic partner or spouse",
    "friend": "Friends or close personal acquaintances who meet socially",
    "coworker": "Coworkers, managers, clients, or workplace contacts",
    "school": "School, class, club, or academic contacts",
    "group": "A multi-person group chat, club channel, or organization room",
    "service": "Automated service, payment, delivery, bank, promotion, or notice feed",
    "unknown": "There is not enough evidence to classify the relationship",
}


def _compact_blocks(blocks: list[dict[str, Any]] | None, limit: int = 10) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for block in (blocks or [])[:limit]:
        if not isinstance(block, dict):
            continue
        result.append(
            {
                "id": str(block.get("id") or ""),
                "date": str(block.get("date") or "")[:10],
                "title": str(block.get("title") or "")[:100],
                "start_time": str(block.get("start_time") or "")[11:16],
                "end_time": str(block.get("end_time") or "")[11:16],
                "flexibility": str(block.get("flexibility") or ""),
                "location_name": str(block.get("location_name") or "")[:120],
                "status": str(block.get("status") or ""),
                "related_room": str(block.get("related_room") or "")[:80],
            }
        )
    return result


def _compact_messages(messages: list[dict[str, Any]] | None, limit: int = 10) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in (messages or [])[-limit:]:
        if not isinstance(item, dict):
            continue
        result.append(
            {
                "role": str(item.get("role") or "")[:20],
                "sender": str(item.get("sender") or "")[:60],
                "text": str(item.get("text") or "")[:400],
                "timestamp": str(item.get("timestamp") or item.get("created_at") or "")[:32],
            }
        )
    return result


def _compact_memories(memories: list[Any] | None, limit: int = 12) -> list[str]:
    facts: list[str] = []
    for item in (memories or [])[:limit]:
        if isinstance(item, dict):
            fact = str(item.get("fact") or "")
        else:
            fact = str(item or "")
        fact = fact.strip()
        if fact:
            facts.append(fact[:200])
    return facts


def _choice_info(result: DecisionResult, key: str) -> tuple[str, float]:
    choice = result.choice(key, "")
    return choice, round(result.choice_probability(key, choice), 4)


def _safe_round(value: float) -> float:
    return round(float(value), 4)


# ---------------------------------------------------------------------------
# Notification / chat appointment judgment
# ---------------------------------------------------------------------------


def judge_notification(
    notification: dict[str, Any],
    *,
    recent_messages: list[dict[str, Any]] | None = None,
    schedule: list[dict[str, Any]] | None = None,
    relationship: dict[str, Any] | None = None,
    today: str = "",
    now: str = "",
) -> dict[str, Any] | None:
    """Judge whether an incoming notification is a actionable plan, chatter or noise."""
    if not decision_model.is_decision_model_enabled():
        return None
    rel = relationship or {}
    state = {
        "message": {
            "text": str(notification.get("text") or "")[:1500],
            "sender": str(notification.get("sender") or "")[:80],
            "room": str(notification.get("room_title") or "")[:120],
            "package_name": str(notification.get("package_name") or "")[:120],
            "timestamp": str(notification.get("timestamp") or "")[:32],
        },
        "recent_room_messages": _compact_messages(recent_messages, limit=8),
        "relationship": {
            "type": str(rel.get("type") or "unknown"),
            "is_group": bool(rel.get("is_group")),
        },
        "schedule_today": _compact_blocks(schedule, limit=8),
        "today": str(today or ""),
        "now": str(now or ""),
    }
    questions: dict[str, dict[str, Any]] = {
        "intent": {
            "type": "choice",
            "instructions": "What action does `message` require from the user's personal schedule assistant? Use `recent_room_messages`, `relationship`, and `schedule_today` as context.",
            "criteria": {
                "NEW_APPOINTMENT": "Proposes, requests, or confirms a new concrete meeting plan that involves the user",
                "UPDATE_APPOINTMENT": "Changes the time, place, or attendance of an existing plan that involves the user",
                "CANCEL_APPOINTMENT": "Cancels or abandons an existing plan that involves the user",
                "CONFIRM_EXISTING": "Only reminds or confirms a plan that is already present in `schedule_today`",
                "PLAN_INCOMPLETE": "Clearly intends a meeting plan with the user, but date, time, or place is missing or ambiguous",
                "CHATTER": "Social chatter, jokes, or a third-party conversation with no plan for the user",
                "SERVICE": "Automated payment, delivery, promotion, verification, or notice unrelated to a personal plan",
                "NOISE": "Empty, emoji, media placeholder, or meaningless notification",
            },
        },
        "directed_to_user": {
            "type": "noul",
            "instructions": "Does `message.text` create or change a plan that the user personally needs to attend or act on?",
            "criteria": {
                "true": "The message is about a meeting/commitment involving the user",
                "false": "The message is about someone else, automated information, or has no user commitment",
            },
        },
        "has_concrete_plan": {
            "type": "noul",
            "instructions": "Does `message.text` state a concrete plan with at least a meeting intent and one of date, time, or place?",
            "criteria": {
                "true": "A specific plan or schedule detail is present",
                "false": "Only vague intent or no plan detail is present",
            },
        },
        "bare_hour": {
            "type": "noul",
            "instructions": "Does `message.text` mention an hour that needs AM/PM resolution from context?",
            "criteria": {
                "true": "A bare hour such as 6시 without AM/PM or 24-hour notation",
                "false": "No hour, or the time of day is explicit",
            },
        },
        "meridiem": {
            "type": "choice",
            "instructions": "If `message.text` contains a bare hour, what time of day does the conversation context or `message.timestamp` indicate?",
            "criteria": {
                "AM": "The plan is clearly in the morning",
                "PM": "The plan is clearly in the afternoon or evening",
                "UNCLEAR": "There is not enough context to choose AM or PM",
            },
        },
        "needs_user_confirmation": {
            "type": "noul",
            "instructions": "Would acting on `message.text` without asking the user risk the wrong date, time, place, or commitment?",
            "criteria": {
                "true": "Important details are missing or ambiguous enough to require confirmation",
                "false": "The message is clear enough to act on safely",
            },
        },
    }
    result = decision_model.decide(
        state,
        questions,
        timeout=float(getattr(decision_model.settings, "DECISION_TIMEOUT_SECONDS", 4.0)),
    )
    if result is None:
        return None
    intent, intent_probability = _choice_info(result, "intent")
    meridiem, meridiem_probability = _choice_info(result, "meridiem")
    return {
        "model": result.model,
        "latency_ms": result.latency_ms,
        "intent": intent,
        "intent_probability": intent_probability,
        "intent_confidence": _safe_round(result.confidence("intent")),
        "directed_to_user": _safe_round(result.noul("directed_to_user")),
        "has_concrete_plan": _safe_round(result.noul("has_concrete_plan")),
        "bare_hour": _safe_round(result.noul("bare_hour")),
        "meridiem": meridiem or "UNCLEAR",
        "meridiem_probability": meridiem_probability,
        "needs_user_confirmation": _safe_round(result.noul("needs_user_confirmation")),
    }


def judge_chat_message(
    user_message: str,
    *,
    recent_chat: list[dict[str, Any]] | None = None,
    schedule: list[dict[str, Any]] | None = None,
    today: str = "",
    now: str = "",
) -> dict[str, Any] | None:
    """Judge a message the user typed directly into the Haru chat."""
    if not decision_model.is_decision_model_enabled():
        return None
    state = {
        "user_message": str(user_message or "")[:1500],
        "recent_chat": _compact_messages(recent_chat, limit=8),
        "schedule_today": _compact_blocks(schedule, limit=8),
        "today": str(today or ""),
        "now": str(now or ""),
    }
    questions: dict[str, dict[str, Any]] = {
        "intent": {
            "type": "choice",
            "instructions": "What does `user_message` mean for the user's personal schedule?",
            "criteria": {
                "NEW_APPOINTMENT": "The user states or asks to create a new concrete meeting plan",
                "UPDATE_APPOINTMENT": "The user wants to change an existing plan",
                "CANCEL_APPOINTMENT": "The user wants to cancel an existing plan",
                "PLAN_INCOMPLETE": "The user intends a meeting plan but date, time, or place is missing or ambiguous",
                "QUESTION": "A question about schedules, places, people, or the app, not a plan declaration",
                "CHATTER": "Greeting, small talk, or unrelated chat",
            },
        },
        "bare_hour": {
            "type": "noul",
            "instructions": "Does `user_message` mention an hour that needs AM/PM resolution from context?",
            "criteria": {
                "true": "A bare hour such as 6시 without AM/PM or 24-hour notation",
                "false": "No hour, or the time of day is explicit",
            },
        },
        "meridiem": {
            "type": "choice",
            "instructions": "If `user_message` contains a bare hour, what time of day do `recent_chat` and `now` indicate?",
            "criteria": {
                "AM": "Clearly morning",
                "PM": "Clearly afternoon or evening",
                "UNCLEAR": "Not enough context",
            },
        },
        "has_concrete_plan": {
            "type": "noul",
            "instructions": "Does `user_message` state a concrete plan with at least a meeting intent and one of date, time, or place?",
            "criteria": {
                "true": "A specific plan or schedule detail is present",
                "false": "Only a vague social invite such as '언제 밥 한번 먹자' is present",
            },
        },
        "needs_user_confirmation": {
            "type": "noul",
            "instructions": "Would creating a schedule entry from `user_message` without asking risk the wrong date, time, place, or commitment?",
            "criteria": {
                "true": "Missing or ambiguous details require confirmation",
                "false": "Clear enough to act on safely",
            },
        },
    }
    result = decision_model.decide(state, questions)
    if result is None:
        return None
    intent, intent_probability = _choice_info(result, "intent")
    meridiem, meridiem_probability = _choice_info(result, "meridiem")
    return {
        "model": result.model,
        "latency_ms": result.latency_ms,
        "intent": intent,
        "intent_probability": intent_probability,
        "intent_confidence": _safe_round(result.confidence("intent")),
        "has_concrete_plan": _safe_round(result.noul("has_concrete_plan")),
        "bare_hour": _safe_round(result.noul("bare_hour")),
        "meridiem": meridiem or "UNCLEAR",
        "meridiem_probability": meridiem_probability,
        "needs_user_confirmation": _safe_round(result.noul("needs_user_confirmation")),
        # The user typed this into Haru chat themselves, so it is always
        # directed at the assistant; prevent is_silent_intent() from treating
        # a confident chat appointment as third-party noise.
        "directed_to_user": 1.0,
    }


def is_silent_intent(judgment: dict[str, Any] | None) -> bool:
    """True only when the model strongly says the message is not for the user."""
    if not judgment:
        return False
    intent = str(judgment.get("intent") or "")
    probability = float(judgment.get("intent_probability") or 0.0)
    directed = float(judgment.get("directed_to_user", 0.0))
    concrete = float(judgment.get("has_concrete_plan", 0.0))
    if (
        intent in NOISE_INTENTS
        and probability >= SILENT_INTENT_MIN_PROB
        and directed <= SILENT_DIRECTED_MAX_PROB
    ):
        return True
    # Vague social invites (e.g. "언제 밥 한번 먹자") can be labelled
    # PLAN_INCOMPLETE, but they are neither directed to the user nor concrete.
    return (
        directed <= SILENT_DIRECTED_MAX_PROB
        and concrete <= 0.35
        and probability >= 0.50
    )


def is_plan_intent(judgment: dict[str, Any] | None) -> bool:
    if not judgment:
        return False
    return (
        str(judgment.get("intent") or "") in PLAN_INTENTS
        and float(judgment.get("intent_probability") or 0.0) >= PLAN_INTENT_MIN_PROB
    )


def meridiem_hint(judgment: dict[str, Any] | None) -> tuple[str, float]:
    if not judgment:
        return "", 0.0
    choice = str(judgment.get("meridiem") or "")
    probability = float(judgment.get("meridiem_probability") or 0.0)
    if choice in {"AM", "PM"} and probability >= MERIDIEM_MIN_PROB:
        return choice, probability
    return "", probability


# ---------------------------------------------------------------------------
# Hook / automation judgment
# ---------------------------------------------------------------------------


def _candidate_summary(candidate: dict[str, Any] | None) -> dict[str, Any]:
    candidate = candidate or {}
    return {
        "decision_type": str(candidate.get("decision_type") or ""),
        "confidence": candidate.get("confidence"),
        "reason": str(candidate.get("reason") or "")[:500],
        "diff_summary": str(candidate.get("diff_summary") or "")[:500],
        "reply_draft": str(candidate.get("reply_draft") or "")[:300],
    }


def judge_hook_event(
    event_type: str,
    event: dict[str, Any],
    deterministic_candidate: dict[str, Any] | None,
    *,
    schedule: list[dict[str, Any]] | None = None,
    location: dict[str, Any] | None = None,
    now: str = "",
) -> dict[str, Any] | None:
    """Judge whether a hook event should be applied, proposed, held or ignored."""
    if not decision_model.is_decision_model_enabled():
        return None
    loc = location or {}
    state = {
        "event": {
            "event_type": str(event_type or ""),
            "payload": event.get("payload") or {},
            "created_at": str(event.get("created_at") or "")[:32],
        },
        "candidate": _candidate_summary(deterministic_candidate),
        "schedule_today": _compact_blocks(schedule, limit=10),
        "location": {
            "label": str(loc.get("label") or "")[:120],
            "updated_at": str(loc.get("updated_at") or "")[:32],
            "has_coords": loc.get("lat") is not None and loc.get("lng") is not None,
        },
        "now": str(now or ""),
    }
    questions: dict[str, dict[str, Any]] = {
        "action": {
            "type": "choice",
            "instructions": "What should the assistant do for `event` given `candidate` and the user's schedule?",
            "criteria": {
                "APPLY": "A schedule change is clearly needed and supported by the evidence",
                "PROPOSE": "A change may be useful but should be shown to the user for approval",
                "HOLD": "Important information is missing or ambiguous; ask the user",
                "NO_CHANGE": "No schedule change is needed",
                "IGNORE": "The event has no relevance to the user's schedule",
            },
        },
        "risk": {
            "type": "choice",
            "instructions": "How risky is applying `candidate` without asking the user?",
            "criteria": {
                "SAFE_AUTO": "Low-risk, reversible, and consistent with the evidence",
                "NEEDS_REVIEW": "The user should confirm before it is applied",
                "DANGEROUS": "Could cause a harmful or inconsistent schedule change",
            },
        },
        "urgency": {
            "type": "score",
            "instructions": "How time-sensitive is `event` for the user?",
            "criteria": [
                "Informational, no time pressure",
                "Should be handled soon",
                "Time-critical",
            ],
        },
    }
    result = decision_model.decide(state, questions)
    if result is None:
        return None
    action, action_probability = _choice_info(result, "action")
    risk, risk_probability = _choice_info(result, "risk")
    return {
        "model": result.model,
        "latency_ms": result.latency_ms,
        "action": action,
        "action_probability": action_probability,
        "action_confidence": _safe_round(result.confidence("action")),
        "risk": risk,
        "risk_probability": risk_probability,
        "urgency": _safe_round(result.score("urgency")),
    }


def judge_auto_apply(
    event_type: str,
    decision: dict[str, Any],
) -> dict[str, Any] | None:
    """Judge whether applying a proposed schedule diff without approval is safe."""
    if not decision_model.is_decision_model_enabled():
        return None
    state = {
        "event_type": str(event_type or ""),
        "decision": {
            "decision_type": str(decision.get("decision_type") or ""),
            "confidence": decision.get("confidence"),
            "reason": str(decision.get("reason") or "")[:500],
            "diff_summary": str(decision.get("diff_summary") or "")[:500],
            "reply_draft": str(decision.get("reply_draft") or "")[:300],
        },
        "before_blocks": _compact_blocks(decision.get("before_blocks"), limit=14),
        "after_blocks": _compact_blocks(decision.get("after_blocks"), limit=14),
    }
    questions: dict[str, dict[str, Any]] = {
        "safe_to_apply": {
            "type": "noul",
            "instructions": "Is applying this schedule change immediately without user approval safe, reversible, and consistent with the event?",
            "criteria": {
                "true": "Low-risk change that is easy to undo and clearly matches the event",
                "false": "The change is risky, surprising, based on weak evidence, or touches fixed commitments",
            },
        },
        "reversible": {
            "type": "noul",
            "instructions": "Can the user undo this schedule change with one undo action?",
            "criteria": {
                "true": "A single undo restores the previous schedule",
                "false": "Undo is difficult or information would be lost",
            },
        },
        "risk": {
            "type": "choice",
            "instructions": "Classify the risk of auto-applying this schedule change without asking.",
            "criteria": {
                "SAFE_AUTO": "Safe to apply automatically",
                "NEEDS_REVIEW": "User confirmation is required",
                "DANGEROUS": "Must not be applied automatically",
            },
        },
    }
    result = decision_model.decide(state, questions)
    if result is None:
        return None
    risk, risk_probability = _choice_info(result, "risk")
    return {
        "model": result.model,
        "latency_ms": result.latency_ms,
        "safe_to_apply": _safe_round(result.noul("safe_to_apply")),
        "reversible": _safe_round(result.noul("reversible")),
        "risk": risk,
        "risk_probability": risk_probability,
    }


def judge_event_ended(
    event: dict[str, Any],
    *,
    target_block: dict[str, Any] | None = None,
    location: dict[str, Any] | None = None,
    deterministic_candidate: dict[str, Any] | None = None,
    finding: dict[str, Any] | None = None,
    now: str = "",
) -> dict[str, Any] | None:
    """Judge attendance/completion for a finished schedule block."""
    if not decision_model.is_decision_model_enabled():
        return None
    loc = location or {}
    finding = finding or {}
    state = {
        "event": {
            "event_id": str((event.get("payload") or {}).get("event_id") or ""),
            "created_at": str(event.get("created_at") or "")[:32],
        },
        "target_event": _compact_blocks([target_block] if target_block else [], limit=1),
        "location": {
            "label": str(loc.get("label") or "")[:120],
            "updated_at": str(loc.get("updated_at") or "")[:32],
            "lat": loc.get("lat"),
            "lng": loc.get("lng"),
        },
        "candidate": _candidate_summary(deterministic_candidate),
        "finding": {
            key: finding.get(key)
            for key in (
                "status",
                "phase",
                "at_destination",
                "location_fresh",
                "distance_m",
                "eta",
                "delay_minutes",
                "will_miss",
            )
        },
        "now": str(now or ""),
    }
    questions: dict[str, dict[str, Any]] = {
        "attendance": {
            "type": "choice",
            "instructions": "Given `target_event`, `location`, `candidate`, and `now`, did the user attend the event?",
            "criteria": {
                "ATTENDED": "Evidence indicates the user reached or attended the event",
                "MISSED": "Evidence indicates the user did not reach the event",
                "UNCLEAR": "There is not enough evidence to decide",
            },
        },
        "action": {
            "type": "choice",
            "instructions": "What should the assistant do with `target_event` now?",
            "criteria": {
                "MARK_COMPLETED": "Mark the event completed",
                "ASK_USER": "Ask the user whether they attended or want to cancel",
                "CANCEL_EVENT": "Cancel the event",
                "NO_CHANGE": "Leave the event unchanged",
            },
        },
    }
    result = decision_model.decide(state, questions)
    if result is None:
        return None
    attendance, attendance_probability = _choice_info(result, "attendance")
    action, action_probability = _choice_info(result, "action")
    return {
        "model": result.model,
        "latency_ms": result.latency_ms,
        "attendance": attendance,
        "attendance_probability": attendance_probability,
        "action": action,
        "action_probability": action_probability,
    }


# ---------------------------------------------------------------------------
# Relationship inference
# ---------------------------------------------------------------------------


def judge_relationship(
    room_title: str,
    *,
    package_name: str = "",
    messages: list[dict[str, Any]] | None = None,
    memories: list[Any] | None = None,
) -> dict[str, Any] | None:
    """Classify the user's relationship with a chat room for tailored help."""
    if not decision_model.is_decision_model_enabled():
        return None
    participants = sorted(
        {
            str(item.get("sender") or "").strip()
            for item in (messages or [])
            if isinstance(item, dict) and str(item.get("sender") or "").strip()
        }
    )[:12]
    state = {
        "room_title": str(room_title or "")[:120],
        "package_name": str(package_name or "")[:120],
        "participants": participants,
        "recent_messages": _compact_messages(messages, limit=12),
        "known_facts": _compact_memories(memories, limit=12),
    }
    questions: dict[str, dict[str, Any]] = {
        "relationship": {
            "type": "choice",
            "instructions": "What is the user's relationship with `room_title`? Use `participants`, `recent_messages`, `known_facts`, and `package_name`.",
            "criteria": _RELATIONSHIP_CRITERIA,
        },
        "is_group": {
            "type": "noul",
            "instructions": "Is this a multi-person group chat or organization channel rather than a one-to-one conversation?",
            "criteria": {
                "true": "Multiple participants or a group/club/organization context",
                "false": "A one-to-one personal or service conversation",
            },
        },
        "closeness": {
            "type": "score",
            "instructions": "How close is the user to this room/contact?",
            "criteria": ["Distant or formal", "Friendly", "Close or intimate"],
        },
        "intervention": {
            "type": "choice",
            "instructions": "How actively should the assistant participate in this room?",
            "criteria": {
                "NORMAL": "Can proactively help with plans and reminders in this room",
                "CAUTIOUS": "Should be careful and confirm before acting",
                "INFO_ONLY": "Only summarize information; avoid social engagement and planning",
            },
        },
    }
    result = decision_model.decide(state, questions)
    if result is None:
        return None
    rel_type, rel_probability = _choice_info(result, "relationship")
    intervention, intervention_probability = _choice_info(result, "intervention")
    if rel_type not in _RELATIONSHIP_LABELS:
        rel_type = "unknown"
    return {
        "model": result.model,
        "latency_ms": result.latency_ms,
        "type": rel_type,
        "label": _RELATIONSHIP_LABELS.get(rel_type, _RELATIONSHIP_LABELS["unknown"]),
        "type_probability": rel_probability,
        "type_confidence": _safe_round(result.confidence("relationship")),
        "is_group": _safe_round(result.noul("is_group")),
        "closeness": _safe_round(result.score("closeness")),
        "intervention": intervention,
        "intervention_probability": intervention_probability,
    }
