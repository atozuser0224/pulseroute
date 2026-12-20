"""Reusable phone-use capability: task queue, result reporting, and chat follow-up.

Any backend feature (chat, automation hooks, plugins, notifications) can call
``request_task`` (or POST /api/phone/use/tasks) to ask the Android Phone Agent to
perform a goal. The Android client claims pending tasks, runs the accessibility
agent, and posts the result back; this module turns that result into a chat reply
so the user's conversation continues when the app returns to the foreground.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from backend import db

LOGGER = logging.getLogger("pulseroute.phone_use")

VALID_STATUSES = {"PENDING", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"}


def request_task(
    goal: str,
    source: str = "manual",
    conversation_id: str = "",
) -> dict[str, Any]:
    """Queue a phone-use task and return the stored task record."""
    clean_goal = str(goal or "").strip()
    if not clean_goal:
        raise ValueError("phone use goal is empty")
    return db.create_phone_use_task(
        goal=clean_goal,
        source=str(source or "manual")[:40],
        conversation_id=str(conversation_id or "")[:80],
    )


def pending_tasks(limit: int = 5) -> list[dict[str, Any]]:
    return db.get_phone_use_tasks(status="PENDING", limit=limit)


def claim_task(task_id: str, client_id: str = "android") -> dict[str, Any] | None:
    return db.claim_phone_use_task(task_id, client_id=client_id)


def get_task(task_id: str) -> dict[str, Any] | None:
    return db.get_phone_use_task(task_id)


def update_progress(task_id: str, progress: dict[str, Any]) -> dict[str, Any] | None:
    return db.update_phone_use_task(task_id, progress=progress or {})


def _completed_sentences(result: dict[str, Any]) -> list[str]:
    out: list[str] = []
    plan = result.get("plan")
    if isinstance(plan, list):
        for item in plan:
            if isinstance(item, dict):
                text = str(item.get("text") or item.get("sentence") or "").strip()
                status = str(item.get("status") or "").lower()
                if text and status in {"done", "completed"} and text not in out:
                    out.append(text)
            elif isinstance(item, str) and item.strip() and item not in out:
                out.append(item.strip())
    for item in result.get("completed") or []:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out[:12]


def _fallback_analysis(task: dict[str, Any], result: dict[str, Any]) -> str:
    goal = str(task.get("goal") or result.get("goal") or "휴대폰 작업").strip()
    status = str(result.get("status") or result.get("outcome") or "COMPLETED").upper()
    reply = str(result.get("reply") or "").strip()
    summary = str(result.get("summary") or "").strip()
    completed = _completed_sentences(result)
    lines: list[str] = []
    if status in {"FAILED", "ERROR"}:
        lines.append(f"휴대폰에서 **{goal}** 작업을 끝내지 못했어요.")
        if reply:
            lines.append(reply)
        elif summary:
            lines.append(summary)
        else:
            lines.append("중간에 멈췄어요. 다시 시도해 볼까요?")
    else:
        lines.append(f"휴대폰에서 **{goal}** 작업을 마쳤어요.")
        if reply:
            lines.append(reply)
        elif summary:
            lines.append(summary)
        if completed:
            lines.append("완료한 문장: " + " · ".join(completed))
    lines.append("이어서 할 일이 있으면 말씀해 주세요.")
    return "\n\n".join(lines)


async def _analyze_result(task: dict[str, Any], result: dict[str, Any]) -> str:
    """Generate a natural in-app follow-up message from the phone result."""
    try:
        from backend.agent.llm import is_live_llm_configured, get_llm
    except Exception:  # pragma: no cover - optional dependency at runtime
        return _fallback_analysis(task, result)

    if not is_live_llm_configured():
        return _fallback_analysis(task, result)

    goal = str(task.get("goal") or "").strip()
    status = str(result.get("status") or result.get("outcome") or "COMPLETED").upper()
    reply = str(result.get("reply") or "").strip()
    summary = str(result.get("summary") or "").strip()
    plan = result.get("plan") or []
    completed = _completed_sentences(result)
    recent = []
    try:
        for msg in db.get_chat_messages(limit=6):
            role = str(msg.get("role") or "")
            content = str(msg.get("content") or "").strip()
            if content:
                recent.append(f"{role}: {content[:300]}")
    except Exception:
        recent = []
    plan_text = []
    if isinstance(plan, list):
        for item in plan[:10]:
            if isinstance(item, dict):
                text = str(item.get("text") or item.get("sentence") or "").strip()
                item_status = str(item.get("status") or "").strip()
                if text:
                    plan_text.append(f"- {text} ({item_status or 'pending'})")
            elif item:
                plan_text.append(f"- {str(item)[:160]}")
    prompt = (
        "사용자가 하루에게 휴대폰 화면 제어를 부탁했고, 기기가 작업을 마쳤어.\n"
        f"요청한 목표: {goal}\n"
        f"실행 상태: {status}\n"
        f"기기 응답: {reply or '(없음)'}\n"
        f"요약: {summary or '(없음)'}\n"
        f"문장 계획:\n{chr(10).join(plan_text) or '- (없음)'}\n"
        f"완료한 문장: {', '.join(completed) or '(없음)'}\n"
        f"최근 대화:\n{chr(10).join(recent) or '- (없음)'}\n\n"
        "이 결과를 사용자에게 친근한 한국어 해요체로 짧게 보고하고, 바로 이어서 할 수 있는 다음 행동을 "
        "1~2개 제안해. 이미 끝난 일을 다시 시키지 말고, 실패했다면 짧게 이유를 설명하고 재시도할지 물어봐. "
        "내부 도구명·JSON·기술 용어는 쓰지 마. 마크다운은 **강조**와 줄바꿈 정도만 사용해."
    )

    def _invoke() -> str:
        llm = get_llm(streaming=False)
        response = llm.invoke(
            [
                ("system", "너는 사용자의 개인 비서 '하루'다. 휴대폰 작업 결과를 자연스럽게 이어서 설명한다."),
                ("human", prompt),
            ]
        )
        content = getattr(response, "content", response)
        return str(content or "").strip()

    try:
        text = await asyncio.to_thread(_invoke)
        return text[:2000] if text else _fallback_analysis(task, result)
    except Exception as exc:
        LOGGER.warning("phone use analysis LLM failed: %s", exc)
        return _fallback_analysis(task, result)


async def complete_task(
    *,
    task_id: str | None = None,
    goal: str = "",
    source: str = "manual",
    conversation_id: str = "",
    status: str = "COMPLETED",
    outcome: str = "",
    reply: str = "",
    summary: str = "",
    steps: list[dict[str, Any]] | None = None,
    plan: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Store the phone result, generate an in-app analysis, and append it to chat."""
    clean_status = str(status or "COMPLETED").upper()
    if clean_status not in VALID_STATUSES or clean_status in {"PENDING", "RUNNING"}:
        clean_status = "COMPLETED"
    task: dict[str, Any] | None = None
    if task_id:
        task = db.get_phone_use_task(task_id)
    if task is None:
        if not str(goal or "").strip():
            raise ValueError("task_id or goal is required")
        task = db.create_phone_use_task(
            goal=str(goal).strip(),
            source=str(source or "manual")[:40],
            conversation_id=str(conversation_id or "")[:80],
        )

    if task.get("status") == "COMPLETED" and task.get("analysis"):
        return {"task": task, "message": None, "duplicate": True}

    result = {
        "status": clean_status,
        "outcome": str(outcome or clean_status)[:40],
        "reply": str(reply or "")[:4000],
        "summary": str(summary or "")[:4000],
        "steps": list(steps or [])[:300],
        "plan": list(plan or [])[:30],
    }
    updated = db.update_phone_use_task(
        task["id"],
        status=clean_status,
        result=result,
        finished_at=db.now_iso(),
    ) or task
    analysis = await _analyze_result(updated, result)
    saved_message = db.save_chat_message(
        role="assistant",
        content=analysis,
        tool_events=[
            {
                "tool": "phone_use",
                "input": {"goal": task.get("goal", ""), "source": task.get("source", ""), "task_id": task["id"]},
                "output": result,
                "duration_ms": 0,
            }
        ],
    )
    final_task = db.update_phone_use_task(task["id"], analysis=analysis) or updated
    return {"task": final_task, "message": saved_message, "duplicate": False}
