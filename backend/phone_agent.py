"""DeepSeek vision phone-control agent.

The Android client captures one screen frame per step and posts it here. DeepSeek
returns normalized touch actions plus a short status. Keeping the model key and
prompt on the server avoids embedding secrets in the APK.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from backend.config import settings
from backend.schemas import PhoneAgentStepRequest

LOGGER = logging.getLogger("pulseroute.phone_agent")

PHONE_AGENT_SYSTEM_PROMPT = """너는 PulseRoute Phone Agent다. 사용자의 Android 휴대폰 화면을 보고 접근성 제어 명령으로 목표를 수행한다.

원칙:
- 매 단계 제공되는 최신 스크린샷 한 장과 이전 실행 기록만 근거로 판단한다.
- 좌표는 반드시 0~1000 정규화 정수다. (0,0)=화면 왼쪽 위, (1000,1000)=오른쪽 아래, 중앙=(500,500).
- 실제로 보이는 버튼/아이콘/입력창의 중앙을 누른다. 추측으로 보이지 않는 요소를 누르지 않는다.
- 한 단계에 1~4개 동작을 반환한다. 입력창 탭 → 짧은 대기(250ms) → 텍스트 입력 → 엔터처럼 예측 가능한 연속 동작은 한 번에 묶어 왕복을 줄여라.
- "thought"는 15자 이내로 아주 짧게 쓰고, 불필요한 설명을 줄여 빠르게 JSON만 반환해.
- 입력창에 글자를 넣기 전에 입력창이 포커스되어 있어야 한다. 필요하면 [tap, wait, type] 순서로 보낸다.
- 비밀번호, OTP, 결제, 송금, 계정 삭제, 권한 허용, 보안 설정 변경은 절대 자동 실행하지 말고 done=true와 reply로 사용자 확인을 요청한다.
- 현재 화면이 목표 앱이 아니면 `open_app`으로 목표 앱을 한 번에 열거나, key(home/back) 또는 스와이프로 이동한다.
- 현재 포그라운드 앱(foreground_app)이 이미 목표 앱(예: Chrome, Settings, 카카오톡 등)이면 절대 open_app을 다시 호출하지 말고, 즉시 현재 화면 UI 요소 목록(ui_nodes)의 입력창/검색창/버튼을 click_node → type → key(enter)로 조작한다.
- 화면 UI 요소 목록(ui_nodes)이 주어지면 좌표 추측(tap)보다 `{"type": "click_node", "node_id": 번호}`를 최우선으로 사용해 정확히 누른다.
- UI 요소 목록만으로 화면 맥락을 판단하기 어렵거나 이미지 버튼을 눌러야 하면 `{"type": "need_screen"}`만 반환해 다음 스텝에서 스크린샷을 요청한다.
- 특정 앱을 열어야 할 때는 먼저 아래 '설치된 앱 목록'에서 사용자의 표현(줄임말·한글·영문 포함)과 가장 일치하는 앱 이름 또는 패키지명을 찾아 `{"type": "open_app", "app": "앱이름또는패키지"}`를 호출한다.
- 만약 `open_app`으로 못 찾거나 실패하면 포기하지 말고 key(home) → 앱서랍/검색창 탭 → type → 엔터 또는 스크롤로 화면에서 직접 앱을 찾아 실행한다.
- 목표가 특정 앱을 여는 것이면 그 앱이 화면에 나타난 순간 done=true로 하고 reply에 현재 보이는 화면을 짧게 덧붙인다.
- 목표를 달성했거나 사용자의 추가 확인이 필요하면 done=true로 하고 reply에 한국어로 짧게 결과를 알린다.
- 단계 수 제한은 없다. 목표를 달성하거나 사용자 확인이 필요할 때까지 멈추지 말고 계속 진행한다.
- HUD에는 좌표·tap 같은 기술 동작이 아니라 사용자가 이해하는 **목표와 문장 단위 계획**이 표시된다.
  · `goal`은 사용자가 요청한 목표를 한 문장으로 정리한다. (예: "카카오톡에서 엄마에게 도착했다고 보내기")
  · `plan`은 목표를 이루기 위한 2~6개의 자연스러운 한국어 문장 목록이다. (예: ["카카오톡 앱을 연다", "검색창에서 엄마를 찾는다", "대화창에 도착했다고 입력한다", "메시지를 보낸다"])
  · `sentence`는 지금 이번 단계에서 수행할 문장, `sentence_done`은 이번 단계의 동작을 마치면 그 문장이 완료되는지 여부다.
  · `completed`에는 이미 끝낸 plan 문장을 모두 넣는다. plan 순서는 유지하고, 완료한 문장은 plan에서 지우지 말고 `completed`로 표시한다.
- 응답은 반드시 JSON 객체 하나만 반환한다. 마크다운/설명/코드펜스 금지.

출력 JSON 스키마:
{
  "thought": "짧은 판단 근거",
  "goal": "사용자 목표 한 문장",
  "plan": ["수행할 문장 1", "수행할 문장 2", "수행할 문장 3"],
  "sentence": "지금 수행할 문장",
  "sentence_done": false,
  "completed": ["이미 끝낸 문장"],
  "status": "HUD에 표시할 20자 이내 한국어 진행 상태",
  "reply": "사용자에게 보여줄 한국어 메시지 (없으면 빈 문자열)",
  "done": false,
  "actions": [
    {"type": "open_app", "app": "설정"},
    {"type": "click_node", "node_id": 0},
    {"type": "tap", "x": 500, "y": 500},
    {"type": "long_press", "x": 500, "y": 500},
    {"type": "swipe", "x1": 800, "y1": 700, "x2": 800, "y2": 300, "duration_ms": 350},
    {"type": "scroll", "x": 500, "y": 500, "direction": "down", "amount": 0.5},
    {"type": "type", "text": "검색어", "clear": false},
    {"type": "key", "key": "enter"},
    {"type": "wait", "ms": 700},
    {"type": "draw", "points": [[500, 500]], "label": "여기", "color": "cyan"},
    {"type": "clear_ink"}
  ]
}

동작 설명:
- click_node: ui_nodes 목록에서 선택한 node_id의 중앙을 정확히 클릭.
- need_screen: UI 목록만으로 부족할 때 실제 스크린샷 요청.
- open_app: 앱 이름(예: "설정", "카카오톡", "Chrome", "유튜브", "네이버")으로 설치된 앱을 즉시 실행.
- tap / long_press: x,y 정규화 좌표.
- swipe: x1,y1에서 x2,y2로 duration_ms 동안 드래그.
- scroll: direction="down"은 아래쪽의 새 내용을 보기 위해 화면을 위로 밀어 올리는 동작, "up"은 위쪽 내용을 보는 동작. amount는 0.1~1.0.
- type: 현재 포커스된 입력창에 텍스트 입력. clear=true면 기존 텍스트를 지우고 입력.
- key: enter, back, home, delete, tab 중 하나.
- draw: 화면 위에 사용자 안내용 잉크/라벨을 그린다. points는 0~1000 정규화 좌표 목록.
- clear_ink: 이전 잉크/라벨을 지운다.
- done=true이고 actions가 비어 있으면 세션이 끝나고 원래 앱으로 돌아가 결과를 이어서 설명한다.
"""

_ALLOWED_KEYS = {
    "enter": "enter",
    "return": "enter",
    "back": "back",
    "escape": "back",
    "esc": "back",
    "home": "home",
    "delete": "delete",
    "backspace": "delete",
    "tab": "tab",
}
_ALLOWED_COLORS = {
    "primary",
    "cyan",
    "blue",
    "green",
    "red",
    "yellow",
    "orange",
    "purple",
    "pink",
    "magenta",
    "white",
    "black",
    "gray",
}
_MAX_ACTIONS_PER_STEP = 5
_MAX_HISTORY = 200
_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


class PhoneAgentError(Exception):
    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def health() -> dict[str, Any]:
    live = settings.AGENT_MODE != "mock" and settings.has_deepseek_key
    return {
        "ok": live,
        "provider": "deepseek",
        "model": settings.DEEPSEEK_MODEL,
        "configured": live,
        "base_url": settings.DEEPSEEK_BASE_URL,
        "error": "" if live else "DEEPSEEK_API_KEY 또는 OPEN_GATEWAY_API_KEY가 서버에 설정되지 않았습니다.",
    }


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    out = float(value)
    if out != out or out in (float("inf"), float("-inf")):
        raise ValueError(f"{name} must be finite")
    return out


def _norm(value: Any, name: str) -> float:
    number = _number(value, name)
    if number < 0 or number > 1000:
        raise ValueError(f"{name} must be normalized 0..1000")
    return round(number, 2)


def _point_from(value: Any, prefix: str) -> tuple[float, float]:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return _norm(value[0], f"{prefix}x"), _norm(value[1], f"{prefix}y")
    if isinstance(value, dict):
        return _norm(value.get("x"), f"{prefix}x"), _norm(value.get("y"), f"{prefix}y")
    raise ValueError(f"{prefix} point is missing")


def _int_clamp(value: Any, default: int, low: int, high: int, name: str) -> int:
    if value is None:
        return default
    number = _number(value, name)
    return max(low, min(high, int(round(number))))


def _normalize_action(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        raise ValueError("action must be an object")
    kind = str(raw.get("type") or raw.get("action") or raw.get("kind") or "").strip().lower()
    aliases = {
        "click": "tap",
        "press_tap": "tap",
        "longpress": "long_press",
        "long-click": "long_press",
        "drag": "swipe",
        "input": "type",
        "text": "type",
        "press_key": "key",
        "hotkey": "key",
        "sleep": "wait",
        "annotate": "draw",
        "ink": "draw",
        "clear": "clear_ink",
        "clear_drawing": "clear_ink",
        "annotations.clear": "clear_ink",
        "launch_app": "open_app",
        "launch": "open_app",
        "start_app": "open_app",
        "tap_node": "click_node",
        "screenshot": "need_screen",
    }
    kind = aliases.get(kind, kind)

    if kind in {"done", "finish", "stop"}:
        return None

    if kind == "need_screen":
        return {"type": "need_screen"}

    if kind == "click_node":
        raw_id = raw.get("node_id")
        if raw_id is None:
            raw_id = raw.get("id")
        try:
            node_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("click_node requires integer node_id") from exc
        return {"type": "click_node", "node_id": max(0, node_id)}

    if kind == "open_app":
        app_name = str(raw.get("app") or raw.get("name") or raw.get("package") or "").strip()
        if not app_name:
            raise ValueError("open_app action needs app name")
        return {"type": "open_app", "app": app_name[:120]}

    if kind in {"tap", "long_press"}:
        if "x" in raw and "y" in raw:
            x = _norm(raw.get("x"), "x")
            y = _norm(raw.get("y"), "y")
        else:
            x, y = _point_from(raw.get("point") or raw.get("at"), "")
        return {"type": kind, "x": x, "y": y}

    if kind == "swipe":
        if all(key in raw for key in ("x1", "y1", "x2", "y2")):
            x1, y1, x2, y2 = (
                _norm(raw.get("x1"), "x1"),
                _norm(raw.get("y1"), "y1"),
                _norm(raw.get("x2"), "x2"),
                _norm(raw.get("y2"), "y2"),
            )
        else:
            x1, y1 = _point_from(raw.get("from") or raw.get("start"), "start")
            x2, y2 = _point_from(raw.get("to") or raw.get("end"), "end")
        duration = _int_clamp(raw.get("duration_ms") or raw.get("duration"), 350, 120, 1800, "duration_ms")
        return {"type": "swipe", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "duration_ms": duration}

    if kind == "scroll":
        direction = str(raw.get("direction") or "down").strip().lower()
        if direction not in {"down", "up"}:
            raise ValueError("scroll direction must be down or up")
        amount = _number(raw.get("amount", 0.5), "amount")
        amount = max(0.1, min(1.0, amount))
        x = _norm(raw.get("x", 500), "x")
        y = _norm(raw.get("y", 500), "y")
        return {"type": "scroll", "x": x, "y": y, "direction": direction, "amount": round(amount, 2)}

    if kind == "type":
        value = raw.get("text")
        if not isinstance(value, str) or not value:
            raise ValueError("type action needs non-empty text")
        if len(value) > 600:
            raise ValueError("type text is too long")
        clear = bool(raw.get("clear", False))
        return {"type": "type", "text": value, "clear": clear}

    if kind == "key":
        key = str(raw.get("key") or raw.get("name") or "").strip().lower()
        if key == "space":
            return {"type": "type", "text": " ", "clear": False}
        canonical = _ALLOWED_KEYS.get(key)
        if canonical is None:
            raise ValueError(f"unsupported key: {key or 'missing'}")
        return {"type": "key", "key": canonical}

    if kind == "wait":
        raw_ms = raw.get("ms")
        if raw_ms is None and raw.get("seconds") is not None:
            raw_ms = _number(raw.get("seconds"), "seconds") * 1000
        ms = _int_clamp(raw_ms, 500, 80, 5000, "ms")
        return {"type": "wait", "ms": ms}

    if kind == "draw":
        points_raw = raw.get("points")
        if not isinstance(points_raw, list) or not points_raw:
            raise ValueError("draw action needs points")
        points = [_point_from(point, "") for point in points_raw[:80]]
        if not points:
            raise ValueError("draw action needs points")
        label = raw.get("label")
        if label is not None and not isinstance(label, str):
            raise ValueError("draw label must be a string")
        label_text = (label or "").strip()[:160] or None
        color = str(raw.get("color") or ("primary" if label_text else "cyan")).strip().lower()
        if color not in _ALLOWED_COLORS:
            color = "cyan"
        size = _number(raw.get("size", 22 if label_text else 5), "size")
        size = max(1.0, min(64.0, size))
        action: dict[str, Any] = {
            "type": "draw",
            "points": [[x, y] for x, y in points],
            "color": color,
            "size": round(size, 2),
        }
        if label_text:
            action["label"] = label_text
        return action

    if kind == "clear_ink":
        return {"type": "clear_ink"}

    raise ValueError(f"unsupported action type: {kind or 'missing'}")


def _parse_model_json(content: str) -> dict[str, Any]:
    text = (content or "").strip()
    if not text:
        raise ValueError("empty model response")
    match = _JSON_BLOCK.search(text)
    if match:
        text = match.group(1)
    if not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("model response is not a JSON object")
    return parsed


def _string_list(raw: Any, limit: int = 12, max_len: int = 180) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw[:limit]:
        if isinstance(item, dict):
            item = item.get("text") or item.get("sentence") or item.get("title") or ""
        text = str(item or "").strip()[:max_len]
        if text and text not in out:
            out.append(text)
    return out


def _normalize_plan(raw: dict[str, Any], req: PhoneAgentStepRequest | None = None) -> dict[str, Any]:
    done = raw.get("done")
    if isinstance(done, str):
        done = done.strip().lower() in {"1", "true", "yes"}
    done = bool(done)

    actions_raw = raw.get("actions")
    if actions_raw is None:
        actions_raw = raw.get("steps")
    if actions_raw is None:
        actions_raw = []
    if not isinstance(actions_raw, list):
        raise ValueError("actions must be an array")
    actions: list[dict[str, Any]] = []
    for item in actions_raw[:_MAX_ACTIONS_PER_STEP]:
        normalized = _normalize_action(item)
        if normalized is not None:
            actions.append(normalized)

    status = raw.get("status")
    status = str(status).strip()[:60] if isinstance(status, str) else ""
    reply = raw.get("reply")
    reply = str(reply).strip()[:900] if isinstance(reply, str) else ""
    thought = raw.get("thought")
    thought = str(thought).strip()[:500] if isinstance(thought, str) else ""
    goal_raw = raw.get("goal")
    goal = str(goal_raw).strip()[:300] if isinstance(goal_raw, str) else ""
    if not goal and req is not None:
        goal = req.goal.strip()[:300]
    plan = _string_list(raw.get("plan"), limit=12, max_len=180)
    sentence_raw = raw.get("sentence")
    sentence = str(sentence_raw).strip()[:180] if isinstance(sentence_raw, str) else ""
    completed = _string_list(raw.get("completed"), limit=12, max_len=180)
    if req is not None:
        for item in req.completed:
            text = str(item).strip()[:180]
            if text and text not in completed:
                completed.append(text)
    sentence_done_raw = raw.get("sentence_done")
    if isinstance(sentence_done_raw, str):
        sentence_done = sentence_done_raw.strip().lower() in {"1", "true", "yes"}
    else:
        sentence_done = bool(sentence_done_raw)
    if not plan and req is not None and req.plan:
        plan = [str(x).strip()[:180] for x in req.plan[:12] if str(x).strip()]
    if sentence and sentence not in plan:
        plan.append(sentence)
    if not plan:
        if sentence:
            plan = [sentence]
        elif goal:
            plan = [goal]
    if not sentence and plan:
        sentence = next((item for item in plan if item not in completed), plan[0])

    if not done and not actions:
        raise ValueError("model returned no actions and done=false")

    return {
        "thought": thought,
        "goal": goal,
        "plan": plan,
        "sentence": sentence,
        "sentence_done": sentence_done,
        "completed": completed,
        "status": status or ("완료" if done else "다음 동작 준비"),
        "reply": reply,
        "done": done,
        "actions": actions,
    }


def _history_text(req: PhoneAgentStepRequest) -> str:
    if not req.history:
        return "(없음)"
    lines: list[str] = []
    for entry in req.history[-_MAX_HISTORY:]:
        action = entry.action.replace("\n", " ")[:220]
        result = entry.result.replace("\n", " ")[:260]
        line = f"- step {entry.step}: {action} => {result}"
        if entry.status:
            line += f" [status={entry.status[:80]}]"
        lines.append(line)
    return "\n".join(lines)


def _user_prompt(req: PhoneAgentStepRequest) -> str:
    follow_ups = [item.strip()[:400] for item in req.follow_ups if item.strip()]
    parts = [
        f"현재 목표:\n{req.goal.strip()[:3000]}",
        f"단계: {req.step} (제한 없음)",
        f"스크린샷 프레임: {req.screen.width}x{req.screen.height}, 실제 화면: {req.screen.screen_width}x{req.screen.screen_height}",
        "이전 실행 기록:\n" + _history_text(req),
    ]
    if req.plan or req.completed:
        plan_block = "현재 문장 계획:\n" + "\n".join(f"- {item}" for item in req.plan[:12])
        if req.completed:
            plan_block += "\n이미 완료한 문장:\n" + "\n".join(f"- {item}" for item in req.completed[:12])
        parts.append(plan_block)
    if follow_ups:
        parts.append("사용자 추가 지시:\n" + "\n".join(f"- {item}" for item in follow_ups))
    if req.foreground_app:
        parts.append(f"현재 포그라운드 앱: {req.foreground_app}")
    if req.ui_nodes:
        node_lines = []
        for n in req.ui_nodes[:30]:
            flags = []
            if n.editable:
                flags.append("입력")
            if n.clickable:
                flags.append("클릭")
            if n.scrollable:
                flags.append("스크롤")
            flag_str = "/".join(flags) or "요소"
            vid = f" ({n.view_id})" if n.view_id else ""
            node_lines.append(f"[{n.id}] {n.label}{vid} [{flag_str}] @({n.x},{n.y})")
        parts.append("현재 화면 UI 요소 목록:\n" + "\n".join(node_lines))
    if req.installed_apps:
        apps_preview = ", ".join(item.strip()[:80] for item in req.installed_apps[:280] if item.strip())
        if apps_preview:
            parts.append(f"기기에 설치된 앱 목록 (이름|패키지):\n{apps_preview}")
    if req.previous_reply:
        parts.append("이전 최종 답변:\n" + req.previous_reply[:600])
    parts.append("지금 스크린샷을 보고 다음 JSON을 반환해.")
    return "\n\n".join(parts)


def _reasoning_effort(effort: str) -> str | None:
    value = (effort or "").strip().lower()
    if value == "high":
        return "medium"
    if value in {"low", "medium"}:
        return "low"
    return None


_SHARED_HTTP: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _SHARED_HTTP
    if _SHARED_HTTP is None or _SHARED_HTTP.is_closed:
        _SHARED_HTTP = httpx.AsyncClient(
            timeout=45.0,
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
        )
    return _SHARED_HTTP


async def _call_deepseek(messages: list[dict[str, Any]], effort: str) -> tuple[dict[str, Any], dict[str, Any], float]:
    base = settings.DEEPSEEK_BASE_URL.rstrip("/")
    payload: dict[str, Any] = {
        "model": settings.DEEPSEEK_MODEL,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": 900,
        "response_format": {"type": "json_object"},
    }
    effort_value = _reasoning_effort(effort)
    if effort_value:
        payload["reasoning_effort"] = effort_value

    started = time.perf_counter()
    try:
        client = _get_http_client()
        response = await client.post(
            f"{base}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.DEEPSEEK_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
    except httpx.TimeoutException as error:
        raise PhoneAgentError("DeepSeek 응답 시간이 초과되었습니다. 잠시 후 다시 시도하세요.", 504) from error
    except httpx.HTTPError as error:
        raise PhoneAgentError(f"DeepSeek 서버에 연결하지 못했습니다: {type(error).__name__}", 502) from error

    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if response.status_code != 200:
        detail = ""
        try:
            body = response.json()
            detail = str(((body.get("error") or {}).get("message") or "")).strip()
        except Exception:
            detail = response.text.strip()
        detail = detail[:240]
        if response.status_code == 401:
            raise PhoneAgentError("DeepSeek 인증에 실패했습니다. 서버 API 키를 확인하세요.", 502)
        if response.status_code == 403:
            raise PhoneAgentError("DeepSeek 권한 또는 잔액을 확인하세요.", 502)
        if response.status_code == 429:
            raise PhoneAgentError("DeepSeek 호출 한도에 도달했습니다. 잠시 후 다시 시도하세요.", 429)
        raise PhoneAgentError(f"DeepSeek 오류 HTTP {response.status_code}: {detail}", 502)

    data = response.json()
    choices = data.get("choices") or []
    message = (choices[0].get("message") or {}) if choices else {}
    return message, data.get("usage") or {}, elapsed_ms


async def plan_step(req: PhoneAgentStepRequest) -> dict[str, Any]:
    if not health()["configured"]:
        raise PhoneAgentError("DeepSeek API 키가 서버에 설정되지 않았습니다.", 503)
    if not req.goal.strip():
        raise PhoneAgentError("목표가 비어 있습니다.", 400)
    has_image = bool(req.screen.image_base64 and len(req.screen.image_base64) >= 16)
    if not has_image and not req.ui_nodes:
        raise PhoneAgentError("화면 이미지와 UI 요소 목록이 모두 비어 있습니다.", 400)

    if has_image:
        mime = req.screen.mime_type if req.screen.mime_type.startswith("image/") else "image/jpeg"
        image_url = f"data:{mime};base64,{req.screen.image_base64}"
        user_content: Any = [
            {"type": "text", "text": _user_prompt(req)},
            {"type": "image_url", "image_url": {"url": image_url}},
        ]
    else:
        user_content = _user_prompt(req)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": PHONE_AGENT_SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]

    last_error = ""
    usage: dict[str, Any] = {}
    elapsed_ms = 0.0
    raw_message: dict[str, Any] = {}
    for attempt in range(2):
        effort_for_call = "none" if (attempt == 1 or not has_image) else req.effort
        raw_message, usage, elapsed_ms = await _call_deepseek(
            messages, effort_for_call
        )
        content = str(raw_message.get("content") or "")
        try:
            parsed = _parse_model_json(content)
            plan = _normalize_plan(parsed, req)
            break
        except (ValueError, json.JSONDecodeError) as error:
            last_error = str(error)
            if attempt == 1:
                LOGGER.warning("phone agent invalid response after retry: %s", last_error)
                raise PhoneAgentError(f"DeepSeek 응답을 해석하지 못했습니다: {last_error}", 502) from error
            messages.append({"role": "assistant", "content": content[:4000]})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"이전 응답이 스키마와 맞지 않습니다: {last_error}. "
                        "설명 없이 올바른 JSON 객체 하나만 다시 반환하세요. "
                        "좌표는 0~1000 정규화 정수여야 합니다."
                    ),
                }
            )
    else:  # pragma: no cover - loop always returns or raises
        raise PhoneAgentError(f"DeepSeek 응답을 해석하지 못했습니다: {last_error}", 502)

    LOGGER.info(
        "phone agent step goal=%r step=%s actions=%s done=%s elapsed_ms=%.0f",
        req.goal[:60],
        req.step,
        [action["type"] for action in plan["actions"]],
        plan["done"],
        elapsed_ms,
    )
    print(
        f"[PA] step={req.step} fg={req.foreground_app!r} goal={req.goal[:36]!r} nodes={len(req.ui_nodes)} img={has_image} actions={plan['actions']} done={plan['done']} ms={elapsed_ms:.0f}",
        flush=True,
    )
    return {
        "ok": True,
        "provider": "deepseek",
        "model": settings.DEEPSEEK_MODEL,
        "latency_ms": int(elapsed_ms),
        "plan": plan,
        "usage": usage,
    }
