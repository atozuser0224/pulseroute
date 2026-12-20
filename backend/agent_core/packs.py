"""Declarative agent packs: the extensible platform layer.

A pack declares which event prefixes it handles, which tools/actions/policy
scope it uses, and an optional deterministic handler. The core schedule agent
is itself described as the ``schedule-core`` pack; additional domains (expense,
weather, transit, team) intercept only their own event prefixes. Unknown or
disabled packs fall back to the core hook agent, so existing behavior is kept.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from backend import db

_SETTINGS_KEY = "agent_pack_settings"
_ALLOWED_OUTCOMES = {"ALERT", "SILENT", "DEFER"}


@dataclass(frozen=True)
class AgentPack:
    id: str
    name: str
    domain: str
    description: str
    event_prefixes: tuple[str, ...]
    tools: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    auto_apply_scope: str = "none"
    intercept: bool = False
    handler: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def _silent(reason: str) -> dict[str, Any]:
    return {"outcome": "SILENT", "reason": reason}


def _alert(
    *,
    kind: str,
    title: str,
    body: str,
    dedupe_key: str = "",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "outcome": "ALERT",
        "alert": {
            "kind": kind,
            "title": title,
            "body": body,
            "dedupe_key": dedupe_key,
            "meta": meta or {},
        },
    }


def _handle_expense(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        amount = int(payload.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0:
        return _silent("금액이 없어 정산 제안을 만들지 않음")
    people = max(2, int(payload.get("people") or 2))
    merchant = str(payload.get("merchant") or "결제처").strip() or "결제처"
    per_person = amount // people
    body = (
        f"{merchant} {amount:,}원 결제 · {people}명 정산 시 1인 {per_person:,}원"
        f"{' (나머지 1원은 마지막 결제자)' if amount % people else ''}"
    )
    dedupe = f"expense:{merchant}:{amount}:{people}:{str(payload.get('date') or '')}"
    return _alert(
        kind="EXPENSE_SPLIT",
        title="정산 제안",
        body=body,
        dedupe_key=dedupe,
        meta={"merchant": merchant, "amount": amount, "people": people},
    )


def _handle_weather(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        rain_prob = int(payload.get("rain_prob") or payload.get("max_rain_prob") or 0)
    except (TypeError, ValueError):
        rain_prob = 0
    raw_temp = payload.get("temp_c")
    try:
        temp_c = float(raw_temp) if raw_temp is not None else None
    except (TypeError, ValueError):
        temp_c = None
    umbrella = bool(payload.get("umbrella")) or rain_prob >= 60
    extreme = temp_c is not None and (temp_c <= 0 or temp_c >= 33)
    condition = str(payload.get("condition") or "").strip().lower()
    severity = str(payload.get("severity") or "").strip().lower()
    if condition in {"rain", "snow", "storm", "heat", "heatwave", "cold", "coldwave"}:
        umbrella = umbrella or condition in {"rain", "snow", "storm"}
        extreme = extreme or condition in {"heat", "heatwave", "cold", "coldwave"}
    if severity in {"moderate", "high", "severe", "warning"}:
        umbrella = umbrella or not extreme
    if not umbrella and not extreme:
        return _silent("날씨가 일정에 영향을 줄 수준이 아님")
    label = str(payload.get("label") or "현재 위치")
    date = str(payload.get("date") or db.today_str())
    explicit_message = str(payload.get("message") or "").strip()
    if explicit_message:
        body = explicit_message
    else:
        parts: list[str] = []
        if umbrella:
            parts.append(f"강수 확률 {rain_prob}% · 우산을 챙기세요")
        if extreme and temp_c is not None:
            parts.append(f"기온 {temp_c:.0f}°C · 외출 전 대중교통/택시 배차를 미리 확인하세요")
        body = f"{label}: " + " / ".join(parts)
    return _alert(
        kind="WEATHER_ADVISORY",
        title="날씨 주의",
        body=body,
        dedupe_key=f"weather:{date}:{label}:{condition or ('rain' if umbrella else 'temp')}",
        meta={"rain_prob": rain_prob, "temp_c": temp_c, "label": label},
    )


def _handle_transit(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        delay = int(payload.get("delay_minutes") or 0)
    except (TypeError, ValueError):
        delay = 0
    if delay < 10:
        return _silent(f"교통 지연 {delay}분은 알림 기준(10분) 미만")
    title = str(payload.get("title") or payload.get("event_title") or "다음 일정")
    planned = payload.get("planned_minutes")
    current = payload.get("current_minutes")
    route_txt = ""
    if planned is not None and current is not None:
        route_txt = f" (계획 {planned}분 → 현재 {current}분)"
    route_name = str(payload.get("route") or "").strip()
    body = (
        f"{title} 이동 경로가 평소보다 {delay}분 더 걸려요{route_txt}. "
        f"{route_name + ' · ' if route_name else ''}출발 시각을 앞당기거나 택시 전환을 검토하세요."
    )
    event_id = str(payload.get("event_id") or "")
    dedupe = f"transit:{db.today_str()}:{event_id}:{delay // 10}"
    return _alert(
        kind="TRANSIT_DISRUPTION",
        title="교통 지연 감지",
        body=body,
        dedupe_key=dedupe,
        meta={"event_id": event_id, "delay_minutes": delay},
    )


def _handle_team(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    message = str(payload.get("message") or "").strip()
    if not message:
        return _silent("팀 알림 본문 없음")
    team_name = str(payload.get("team_name") or "팀")
    return _alert(
        kind="TEAM_UPDATE",
        title=f"{team_name} 일정 조율",
        body=message,
        dedupe_key=str(payload.get("dedupe_key") or ""),
        meta={"team_id": str(payload.get("team_id") or "")},
    )


_BUILTIN_PACKS: tuple[AgentPack, ...] = (
    AgentPack(
        id="schedule-core",
        name="일정·동선 코어",
        domain="schedule",
        description="알림·위치·시간 트리거를 해석해 이동 재계획과 일정 패치를 제안합니다.",
        event_prefixes=("notification.", "location.", "time.", "schedule.", "phone.", "external.weather.", "external.transit."),
        tools=("routing", "scheduler", "adherence", "policy"),
        actions=("schedule_patch", "reply_draft", "alert"),
        auto_apply_scope="policy.evaluate_auto_apply (TRAVEL, SOFT timing, high-confidence SOFT add)",
    ),
    AgentPack(
        id="expense-split",
        name="지출·정산",
        domain="finance",
        description="결제 알림/이벤트를 받아 인원별 정산 금액을 계산해 알려줍니다.",
        event_prefixes=("external.expense.",),
        tools=("arithmetic",),
        actions=("alert",),
        intercept=True,
        handler=_handle_expense,
    ),
    AgentPack(
        id="weather-watch",
        name="날씨 주의",
        domain="weather",
        description="강수·한파·폭염 신호를 일정 맥락과 함께 알림으로 전달합니다.",
        event_prefixes=("external.weather.alert",),
        tools=("open-meteo",),
        actions=("alert",),
        intercept=True,
        handler=_handle_weather,
    ),
    AgentPack(
        id="transit-watch",
        name="교통 지연 감시",
        domain="mobility",
        description="이동 시간이 계획보다 크게 늘어나면 지연 경고를 보냅니다.",
        event_prefixes=("external.transit.alert",),
        tools=("routing",),
        actions=("alert",),
        intercept=True,
        handler=_handle_transit,
    ),
    AgentPack(
        id="team-coordination",
        name="팀 일정 조율",
        domain="collaboration",
        description="팀 제안·확정 소식을 구성원에게 알립니다.",
        event_prefixes=("external.team.",),
        tools=("teams",),
        actions=("alert",),
        auto_apply_scope="team proposal confirm (explicit human confirmation)",
        intercept=True,
        handler=_handle_team,
    ),
)

_REGISTRY: dict[str, AgentPack] = {pack.id: pack for pack in _BUILTIN_PACKS}


def register_pack(pack: AgentPack) -> None:
    """Register a custom pack (platform extension point)."""
    if not pack.id or not pack.event_prefixes:
        raise ValueError("agent pack requires id and event_prefixes")
    _REGISTRY[pack.id] = pack


def unregister_pack(pack_id: str) -> None:
    if pack_id in {pack.id for pack in _BUILTIN_PACKS}:
        raise ValueError("cannot unregister a built-in pack")
    _REGISTRY.pop(pack_id, None)


def _settings_map() -> dict[str, bool]:
    stored = db.get_device_state(_SETTINGS_KEY)
    if not isinstance(stored, dict):
        return {}
    return {str(k): bool(v) for k, v in stored.items()}


def pack_enabled(pack_id: str) -> bool:
    return _settings_map().get(pack_id, True)


def set_pack_enabled(pack_id: str, enabled: bool) -> dict[str, Any]:
    pack = get_pack(pack_id)
    if pack is None:
        raise KeyError(pack_id)
    settings_map = _settings_map()
    settings_map[pack.id] = bool(enabled)
    db.set_device_state(_SETTINGS_KEY, settings_map)
    return manifest(pack)


def manifest(pack: AgentPack) -> dict[str, Any]:
    return {
        "id": pack.id,
        "name": pack.name,
        "domain": pack.domain,
        "description": pack.description,
        "event_prefixes": list(pack.event_prefixes),
        "tools": list(pack.tools),
        "actions": list(pack.actions),
        "auto_apply_scope": pack.auto_apply_scope,
        "intercepts_events": bool(pack.intercept),
        "enabled": pack_enabled(pack.id),
        "handler": bool(pack.handler),
    }


def list_packs() -> list[dict[str, Any]]:
    return [manifest(pack) for pack in _REGISTRY.values()]


def get_pack(pack_id: str) -> AgentPack | None:
    return _REGISTRY.get(str(pack_id or ""))


def find_pack_for_event(event_type: str) -> AgentPack | None:
    """Longest-prefix match among enabled packs with a deterministic handler."""
    value = str(event_type or "")
    best: AgentPack | None = None
    best_len = -1
    for pack in _REGISTRY.values():
        if not pack.intercept or pack.handler is None or not pack_enabled(pack.id):
            continue
        for prefix in pack.event_prefixes:
            if value.startswith(prefix) and len(prefix) > best_len:
                best = pack
                best_len = len(prefix)
    return best


def execute_pack(pack_id: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    pack = get_pack(pack_id)
    if pack is None or pack.handler is None:
        raise KeyError(pack_id)
    outcome = pack.handler(str(event_type or ""), payload if isinstance(payload, dict) else {})
    if not isinstance(outcome, dict) or outcome.get("outcome") not in _ALLOWED_OUTCOMES:
        raise ValueError(f"pack {pack_id} returned invalid outcome")
    return outcome
