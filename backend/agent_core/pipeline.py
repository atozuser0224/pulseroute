"""Unified hook-event cycle: triggers -> conditions -> agent -> policy -> action."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from backend import db, hooks_store, phone_use, policy, push
from backend.agent_core import conditions, intervention, packs, triggers
from backend.agent_core.events import AgentEvent


def run_hook_cycle(
    approve_fn: Callable[..., dict[str, Any]] | None = None,
    *,
    max_events: int = 3,
    now: datetime | None = None,
    owner: str = "",
) -> dict[str, Any]:
    """Collect time triggers, claim due events, decide, gate, and persist."""
    current = (now or datetime.now()).replace(microsecond=0)
    config = hooks_store.get_automation_config()
    if not config.get("enabled", True):
        return {"ok": True, "enabled": False, "processed": 0, "changed": False, "events": []}

    triggers.evaluate_time_hooks(current)
    intervention.expire_ignored_decisions(current)
    claimed = hooks_store.claim_hook_events(limit=max_events, owner=owner, now=current)
    processed: list[dict[str, Any]] = []
    changed = False
    had_error = False
    auto_apply = bool(config.get("auto_apply", True))

    from backend.agent.hook_agent import run_hook_agent

    for event in claimed:
        agent_event = AgentEvent.from_record(event)
        skip, skip_reason = conditions.should_skip_event(agent_event, current)
        if skip:
            done = hooks_store.finish_hook_event(
                event["id"], "SKIPPED", result_summary=skip_reason
            )
            processed.append(done)
            continue
        try:
            pack = packs.find_pack_for_event(agent_event.event_type)
            if pack is not None:
                outcome = packs.execute_pack(
                    pack.id, agent_event.event_type, agent_event.payload
                )
                if outcome.get("outcome") == "ALERT":
                    alert_spec = outcome.get("alert") or {}
                    dedupe = str(alert_spec.get("dedupe_key") or "") or f"{pack.id}:{agent_event.id}"
                    alert = db.save_agent_alert(
                        kind=str(alert_spec.get("kind") or "PACK_ALERT"),
                        title=str(alert_spec.get("title") or pack.name),
                        body=str(alert_spec.get("body") or outcome.get("reason") or ""),
                        dedupe_key=dedupe,
                        meta={
                            **(alert_spec.get("meta") or {}),
                            "pack_id": pack.id,
                            "event_type": agent_event.event_type,
                        },
                    )
                    if not alert.get("duplicate"):
                        db.save_chat_message(
                            role="assistant",
                            content=str(alert.get("body") or alert.get("title") or ""),
                            attached_decision_id=None,
                        )
                        push.send_push_alert(alert)
                        changed = True
                    done = hooks_store.finish_hook_event(
                        event["id"],
                        "DONE",
                        result_summary=str(alert.get("body") or alert.get("title") or "")[:200],
                    )
                elif outcome.get("outcome") == "SILENT":
                    done = hooks_store.finish_hook_event(
                        event["id"],
                        "SKIPPED",
                        result_summary=str(outcome.get("reason") or f"{pack.id}: silent")[:500],
                    )
                else:
                    done = None
                if done is not None:
                    processed.append(done)
                    continue

            if agent_event.event_type == "phone.use.request":
                payload = agent_event.payload
                goal = str(payload.get("goal") or payload.get("instruction") or "").strip()
                if not goal:
                    done = hooks_store.finish_hook_event(
                        event["id"], "SKIPPED", result_summary="phone.use.request without goal"
                    )
                    processed.append(done)
                    continue
                task = phone_use.request_task(goal, source=str(payload.get("source") or "hook"))
                summary = f"휴대폰 작업 등록 · {goal} ({task['id']})"
                if payload.get("notify_chat", True):
                    db.save_chat_message(
                        role="assistant",
                        content=f"휴대폰으로 **{goal}** 작업을 실행할게요. 끝나면 결과를 이어서 알려드릴게요.",
                    )
                    changed = True
                done = hooks_store.finish_hook_event(
                    event["id"], "DONE", result_summary=summary
                )
                processed.append(done)
                continue

            decision = run_hook_agent(event)
            status = "DONE"
            summary = str(decision.get("diff_summary") or decision.get("reason") or "")
            decision_id = str(decision.get("id") or "")
            if (
                decision.get("decision_type") == "ACTION_PROPOSED"
                and decision.get("approval_status") == "PENDING"
            ):
                changed = True
                policy_allowed, policy_reason = policy.evaluate_auto_apply(
                    agent_event.event_type, decision
                )
                if auto_apply and approve_fn is not None and policy_allowed:
                    replan = agent_event.event_type not in {
                        "location.updated",
                        "time.departure_window",
                        "time.adherence_check",
                    }
                    try:
                        approved = approve_fn(decision_id, replan_travel=replan)
                    except TypeError:
                        approved = approve_fn(decision_id)
                    decision = approved or decision
                    summary = "자동 반영 · " + str(decision.get("diff_summary") or summary)
                    status = "APPLIED"
                else:
                    prefix = "승인 대기 · "
                    if auto_apply and not policy_allowed:
                        prefix = f"자동 반영 보류 ({policy_reason}) · "
                    summary = prefix + str(decision.get("diff_summary") or summary)
                    db.save_chat_message(
                        role="assistant",
                        content=(
                            f"훅({agent_event.event_type}) 감지: "
                            f"{decision.get('diff_summary') or summary}"
                        ),
                        tool_events=decision.get("tool_calls", []),
                        attached_decision_id=decision_id or None,
                        thought=str(decision.get("reason") or ""),
                    )
            elif decision.get("decision_type") == "HOLD":
                content = str(
                    decision.get("reply_draft") or decision.get("reason") or "확인이 필요해요."
                )
                db.save_chat_message(
                    role="assistant",
                    content=f"훅({agent_event.event_type}): {content}",
                    tool_events=decision.get("tool_calls", []),
                    attached_decision_id=decision_id or None,
                    thought=str(decision.get("reason") or ""),
                )
                changed = True
            done = hooks_store.finish_hook_event(
                event["id"],
                status,
                decision_id=decision_id,
                result_summary=summary,
            )
            processed.append(done)
        except Exception as exc:
            had_error = True
            err = f"{type(exc).__name__}: {exc}"
            done = hooks_store.retry_hook_event(event["id"], err, now=current)
            processed.append(done)
            hooks_store.update_automation_config({"last_error": err})

    success_patch: dict[str, Any] = {"last_cycle_at": db.now_iso()}
    if not had_error:
        # Stale errors from an older deployment/cycle must not stay visible after a
        # successful cycle; diagnostics rely on last_success_at + last_error.
        success_patch["last_error"] = ""
        success_patch["last_success_at"] = db.now_iso()
    if processed:
        last = processed[-1]
        success_patch["last_event_at"] = last.get("processed_at") or db.now_iso()
        success_patch["last_result"] = str(last.get("result_summary") or "")
    hooks_store.update_automation_config(success_patch)
    return {
        "ok": True,
        "enabled": True,
        "processed": len(processed),
        "changed": changed,
        "events": processed,
    }
