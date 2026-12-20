"""Intervention feedback: remember rejected/ignored proposals and suppress repeats.

Inspired by proactive-agent evaluation loops: a proposal is not just accepted
or rejected, an unanswered one eventually becomes IGNORED. Identical proposals
inside a cooldown window are not shown again (Silence by Default).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

from backend import db, tracer
from backend.config import settings

_FINGERPRINT_FIELDS = (
    "date",
    "title",
    "start_time",
    "end_time",
    "flexibility",
    "location_name",
    "status",
)
_DECISION_TYPES_PENDING = {"ACTION_PROPOSED"}


def _stamp(value: datetime) -> str:
    return value.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")


def _block_fields(block: dict[str, Any] | None) -> tuple[Any, ...]:
    if not isinstance(block, dict):
        return ()
    return tuple(block.get(field) for field in _FINGERPRINT_FIELDS)


def decision_fingerprint(
    before_blocks: list[dict[str, Any]] | None,
    after_blocks: list[dict[str, Any]] | None,
) -> str:
    """Stable hash of the concrete schedule patch a decision proposes."""
    before = {
        str(b.get("id")): b for b in (before_blocks or []) if isinstance(b, dict) and b.get("id")
    }
    after = {
        str(b.get("id")): b for b in (after_blocks or []) if isinstance(b, dict) and b.get("id")
    }
    changes: list[tuple[str, str, tuple[Any, ...]]] = []
    for block_id in sorted(set(before) | set(after)):
        old, new = before.get(block_id), after.get(block_id)
        if old is None and new is not None:
            changes.append(("add", block_id, _block_fields(new)))
        elif new is None and old is not None:
            changes.append(("remove", block_id, _block_fields(old)))
        elif old is not None and new is not None:
            diff = tuple(
                (field, new.get(field))
                for field in _FINGERPRINT_FIELDS
                if old.get(field) != new.get(field)
            )
            if diff:
                changes.append(("change", block_id, diff))
    if not changes:
        return ""
    raw = json.dumps(changes, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def recent_negative_feedback(now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """Map patch fingerprint -> latest rejection/ignore inside its cooldown."""
    current = (now or datetime.now()).replace(microsecond=0)
    max_hours = max(
        settings.INTERVENTION_REJECT_COOLDOWN_HOURS,
        settings.INTERVENTION_IGNORE_COOLDOWN_HOURS,
    )
    cutoff = _stamp(current - timedelta(hours=max_hours))
    found: dict[str, dict[str, Any]] = {}
    for action in db.get_action_history(limit=200):
        kind = str(action.get("action") or "")
        if kind not in {"REJECTED", "IGNORED"}:
            continue
        created_at = str(action.get("created_at") or "")
        if created_at < cutoff:
            continue
        decision = db.get_decision(str(action.get("decision_id") or ""))
        if not decision or decision.get("decision_type") != "ACTION_PROPOSED":
            continue
        cooldown = (
            settings.INTERVENTION_REJECT_COOLDOWN_HOURS
            if kind == "REJECTED"
            else settings.INTERVENTION_IGNORE_COOLDOWN_HOURS
        )
        expires = current - timedelta(hours=cooldown)
        if created_at < _stamp(expires):
            continue
        fingerprint = decision_fingerprint(
            decision.get("before_blocks"), decision.get("after_blocks")
        )
        if not fingerprint:
            continue
        existing = found.get(fingerprint)
        if existing is None or str(existing.get("created_at") or "") < created_at:
            found[fingerprint] = {
                "action": kind,
                "decision_id": decision.get("id", ""),
                "feedback": str(action.get("user_feedback") or decision.get("reject_reason") or ""),
                "created_at": created_at,
            }
    return found


def apply_feedback_guard(
    record: dict[str, Any], *, now: datetime | None = None
) -> dict[str, Any]:
    """Downgrade an identical re-proposal to SILENT when recently rejected/ignored."""
    if record.get("decision_type") != "ACTION_PROPOSED":
        return record
    fingerprint = decision_fingerprint(
        record.get("before_blocks"), record.get("after_blocks")
    )
    if not fingerprint:
        return record
    feedback = recent_negative_feedback(now).get(fingerprint)
    if not feedback:
        return record
    label = "거절" if feedback["action"] == "REJECTED" else "무시"
    guarded = dict(record)
    guarded["decision_type"] = "SILENT"
    guarded["requires_approval"] = False
    guarded["approval_status"] = "N/A"
    guarded["diff_summary"] = f"이전에 {label}된 제안과 동일해 재제안을 억제함"
    base_reason = str(record.get("reason") or "").strip()
    guarded["reason"] = (
        f"{base_reason} (최근 동일 제안 {label} 이력으로 재제안 억제)".strip()
    )
    evidence = list(record.get("evidence") or [])
    evidence.append(
        "intervention_suppressed: "
        f"previous={feedback['action']} decision={feedback['decision_id']} "
        f"feedback={feedback['feedback']}"
    )
    guarded["evidence"] = evidence
    return guarded


def expire_ignored_decisions(
    now: datetime | None = None,
    *,
    older_than_hours: float | None = None,
) -> list[dict[str, Any]]:
    """Mark stale unanswered proposals as IGNORED and record feedback history."""
    current = (now or datetime.now()).replace(microsecond=0)
    hours = (
        settings.INTERVENTION_IGNORE_AFTER_HOURS
        if older_than_hours is None
        else older_than_hours
    )
    cutoff = _stamp(current - timedelta(hours=hours))
    expired: list[dict[str, Any]] = []
    for decision in db.get_decisions(limit=200):
        if str(decision.get("approval_status") or "") != "PENDING":
            continue
        if str(decision.get("decision_type") or "") not in _DECISION_TYPES_PENDING:
            continue
        created_at = str(decision.get("created_at") or "")
        if not created_at or created_at > cutoff:
            continue
        decision_id = str(decision.get("id") or "")
        updated = db.update_decision_status(decision_id, "IGNORED", reject_reason="무응답 만료")
        if updated is None:
            continue
        tracer.update_trace_outcome(updated.get("trace_file_path", ""), "IGNORED", "무응답 만료")
        db.add_action_history(decision_id, "IGNORED", "무응답 만료")
        expired.append(updated)
    return expired
