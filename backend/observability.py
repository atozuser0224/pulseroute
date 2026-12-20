"""Agent observability: acceptance, intervention, hook reliability, and alerts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from backend import db, hooks_store


def _parse(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)[:19].replace("Z", ""))
    except Exception:
        return None


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return round(ordered[index], 2)


def build_metrics() -> dict[str, Any]:
    """Compute per-user agent metrics from existing decisions, actions, and hooks."""
    decisions = db.get_decisions(limit=10000)
    by_type: dict[str, int] = {}
    by_status: dict[str, int] = {}
    suppressed = 0
    for decision in decisions:
        kind = str(decision.get("decision_type") or "UNKNOWN")
        by_type[kind] = by_type.get(kind, 0) + 1
        status = str(decision.get("approval_status") or "N/A")
        by_status[status] = by_status.get(status, 0) + 1
        evidence = " ".join(str(item) for item in (decision.get("evidence") or []))
        if kind == "SILENT" and "intervention_suppressed" in evidence:
            suppressed += 1

    proposals = [d for d in decisions if d.get("decision_type") == "ACTION_PROPOSED"]
    decided = [
        d for d in proposals if str(d.get("approval_status")) in {"APPROVED", "REJECTED", "IGNORED"}
    ]
    approved = sum(1 for d in proposals if str(d.get("approval_status")) == "APPROVED")
    rejected = sum(1 for d in proposals if str(d.get("approval_status")) == "REJECTED")
    ignored = sum(1 for d in proposals if str(d.get("approval_status")) == "IGNORED")
    pending = sum(1 for d in proposals if str(d.get("approval_status")) == "PENDING")

    actions: dict[str, int] = {}
    for action in db.get_action_history(limit=100000):
        kind = str(action.get("action") or "UNKNOWN")
        actions[kind] = actions.get(kind, 0) + 1
    approved_actions = actions.get("APPROVED", 0)
    undone_actions = actions.get("UNDONE", 0) + actions.get("UNDO", 0)

    events = hooks_store.list_hook_events(limit=500)
    hooks_by_status: dict[str, int] = {}
    hook_latencies: list[float] = []
    retries = 0
    failed_events: list[dict[str, Any]] = []
    for event in events:
        status = str(event.get("status") or "UNKNOWN")
        hooks_by_status[status] = hooks_by_status.get(status, 0) + 1
        if int(event.get("attempts") or 0) > 1:
            retries += 1
        if status == "FAILED":
            failed_events.append(
                {
                    "id": event.get("id"),
                    "event_type": event.get("event_type"),
                    "error": str(event.get("error") or "")[:200],
                    "attempts": event.get("attempts"),
                    "processed_at": event.get("processed_at"),
                }
            )
        created = _parse(event.get("created_at"))
        processed = _parse(event.get("processed_at"))
        if created and processed and status in {"DONE", "APPLIED", "SKIPPED"}:
            delta = (processed - created).total_seconds()
            if delta >= 0:
                hook_latencies.append(delta)

    alerts = db.get_agent_alerts(limit=500)
    alerts_by_kind: dict[str, int] = {}
    for alert in alerts:
        kind = str(alert.get("kind") or "ALERT")
        alerts_by_kind[kind] = alerts_by_kind.get(kind, 0) + 1

    return {
        "generated_at": db.now_iso(),
        "decisions": {
            "total": len(decisions),
            "by_type": by_type,
            "by_status": by_status,
            "proposals": {
                "total": len(proposals),
                "pending": pending,
                "approved": approved,
                "rejected": rejected,
                "ignored": ignored,
                "decided": len(decided),
                "acceptance_rate": (
                    round(approved / len(decided), 3) if decided else None
                ),
            },
            "intervention_suppressed": suppressed,
        },
        "actions": {
            "by_action": actions,
            "auto_apply_undo_rate": (
                round(undone_actions / approved_actions, 3)
                if approved_actions
                else None
            ),
        },
        "hooks": {
            "total_sampled": len(events),
            "by_status": hooks_by_status,
            "retried_events": retries,
            "avg_latency_seconds": (
                round(sum(hook_latencies) / len(hook_latencies), 2)
                if hook_latencies
                else None
            ),
            "p95_latency_seconds": _p95(hook_latencies),
            "recent_failures": failed_events[:5],
        },
        "alerts": {
            "unacknowledged": len(alerts),
            "by_kind": alerts_by_kind,
        },
    }
