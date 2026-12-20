"""Shared live Deep-Agent invocation and decision parsing.

Notification and hook lanes differ only in prompt, tool set, timeout, and
post-processing. The timeout/JSON/tool-call plumbing lives here once.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass, field
from typing import Any

from deepagents import create_deep_agent

from backend.agent.llm import get_llm, is_live_llm_configured

LIVE_DECISION_TYPES = {"ACTION_PROPOSED", "SILENT", "HOLD", "NO_CHANGE"}
_LIVE_DECISION_ALIASES = {
    "PROPOSE_SCHEDULE_PATCH": "ACTION_PROPOSED",
    "SCHEDULE_PATCH": "ACTION_PROPOSED",
    "PROPOSE_PATCH": "ACTION_PROPOSED",
    "ACTION": "ACTION_PROPOSED",
    "PROPOSE": "ACTION_PROPOSED",
    "SILENCE": "SILENT",
    "KEEP": "NO_CHANGE",
    "NOCHANGE": "NO_CHANGE",
    "NO_CHANGES": "NO_CHANGE",
    "HOLD_FOR_INFO": "HOLD",
}

DECISION_DEFAULTS: dict[str, Any] = {
    "confidence": 0.9,
    "reason": "",
    "evidence": [],
    "diff_summary": "",
    "reply_draft": "",
    "route_info": None,
    "before_blocks": [],
    "after_blocks": [],
}


def extract_json_block(text: str) -> dict[str, Any] | None:
    cleaned = str(text or "").strip()
    if "```" in cleaned:
        match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
        if match:
            cleaned = match.group(1)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def normalize_live_decision_type(raw: Any) -> str:
    value = str(raw or "").strip().upper()
    return _LIVE_DECISION_ALIASES.get(value, value)


def _parse_tool_content(content: Any) -> Any:
    if isinstance(content, (dict, list)):
        return content
    if not isinstance(content, str):
        return content
    try:
        return json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return content


def collect_live_tool_calls(messages: list[Any]) -> list[dict[str, Any]]:
    """Pair live Deep Agents tool calls with their ToolMessage outputs for tracing."""
    calls: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for msg in messages:
        for tc in getattr(msg, "tool_calls", None) or []:
            entry = {
                "tool": tc.get("name", "unknown"),
                "input": tc.get("args", {}),
                "output": "recorded_in_langgraph",
                "duration_ms": 0,
            }
            calls.append(entry)
            tc_id = tc.get("id")
            if tc_id:
                by_id[str(tc_id)] = entry
        tc_id = getattr(msg, "tool_call_id", None)
        if tc_id is not None:
            entry = by_id.get(str(tc_id))
            if entry is not None:
                entry["output"] = _parse_tool_content(getattr(msg, "content", ""))
    return calls


def latest_tool_output(
    tool_calls: list[dict[str, Any]], name: str
) -> dict[str, Any] | None:
    for call in reversed(tool_calls):
        if call.get("tool") != name:
            continue
        output = call.get("output")
        if isinstance(output, dict):
            return output
    return None


@dataclass
class LiveAgentResult:
    parsed: dict[str, Any] | None = None
    decision_type: str = ""
    raw_decision_type: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""


def fill_decision_defaults(parsed: dict[str, Any], decision_type: str) -> dict[str, Any]:
    for key, default in DECISION_DEFAULTS.items():
        if parsed.get(key) is None:
            parsed[key] = list(default) if isinstance(default, list) else default
    parsed["decision_type"] = decision_type
    return parsed


def invoke_live_agent(
    *,
    system_prompt: str,
    user_prompt: str,
    tools: list[Any],
    timeout_seconds: float,
) -> LiveAgentResult:
    """Run one live Deep Agent turn, bounded by timeout, and parse its decision."""
    if not is_live_llm_configured():
        return LiveAgentResult(error="live_llm_unavailable")
    try:
        agent = create_deep_agent(
            model=get_llm(streaming=False),
            tools=tools,
            system_prompt=system_prompt,
        )
        pool = ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(agent.invoke, {"messages": [{"role": "user", "content": user_prompt}]})
        try:
            result = fut.result(timeout=timeout_seconds)
        except FuturesTimeout:
            return LiveAgentResult(error="live_llm_timeout")
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    except Exception as exc:
        return LiveAgentResult(error=f"live_llm_error:{type(exc).__name__}")

    messages = result.get("messages", []) if isinstance(result, dict) else []
    last_content = ""
    if messages:
        last_msg = messages[-1]
        last_content = getattr(last_msg, "content", "") or str(last_msg)
    parsed = extract_json_block(last_content)
    if parsed is None:
        return LiveAgentResult(error="live_output_unstructured")
    raw_decision_type = str(parsed.get("decision_type") or "").strip().upper()
    decision_type = normalize_live_decision_type(raw_decision_type)
    if decision_type not in LIVE_DECISION_TYPES:
        return LiveAgentResult(error="live_output_unstructured")
    return LiveAgentResult(
        parsed=fill_decision_defaults(parsed, decision_type),
        decision_type=decision_type,
        raw_decision_type=raw_decision_type,
        tool_calls=collect_live_tool_calls(messages),
    )
