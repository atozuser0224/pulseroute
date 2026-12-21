"""Deterministic safety policy for automatic schedule application."""

from __future__ import annotations

from typing import Any


_MEANINGFUL_FIELDS = (
    "date",
    "start_time",
    "end_time",
    "title",
    "location_name",
    "flexibility",
    "status",
    "related_room",
)

_SOFT_TIMING_FIELDS = frozenset({"start_time", "end_time", "status"})
_SOFT_ADD_REQUIRED_FIELDS = ("title", "location_name", "start_time", "end_time")
_SOFT_ADD_CONFIDENCE = 0.9


def _flexibility(block: dict[str, Any] | None) -> str:
    if block is None:
        return ""
    return str(block.get("flexibility") or "").upper()


def _is_travel_pair(
    old: dict[str, Any] | None, new: dict[str, Any] | None
) -> bool:
    """True when every present side of a changed block is TRAVEL."""
    present = [block for block in (old, new) if block is not None]
    return bool(present) and all(_flexibility(block) == "TRAVEL" for block in present)


def _deterministic_auto_apply(event_type: str, decision: dict[str, Any]) -> tuple[bool, str]:
    """Deterministic structural policy and baseline allowlist.

    Rules are conservative:
    - TRAVEL-only changes are always allowed.
    - time.event_ended: non-TRAVEL blocks may only flip status to COMPLETED.
    - location.updated / time.departure_window / time.adherence_check: SOFT
      blocks may only change start_time / end_time / status.
    - notification.received: high-confidence new SOFT appointments may be added.
    """
    before = decision.get("before_blocks")
    after = decision.get("after_blocks")
    before_by_id = {
        str(block.get("id")): block
        for block in before or []
        if isinstance(block, dict) and block.get("id") is not None
    }
    after_by_id = {
        str(block.get("id")): block
        for block in after or []
        if isinstance(block, dict) and block.get("id") is not None
    }

    changed_ids = before_by_id.keys() ^ after_by_id.keys()
    changed_pairs: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = [
        (before_by_id.get(block_id), after_by_id.get(block_id))
        for block_id in changed_ids
    ]
    changed_pairs.extend(
        (before_by_id[block_id], after_by_id[block_id])
        for block_id in before_by_id.keys() & after_by_id.keys()
        if any(
            before_by_id[block_id].get(field) != after_by_id[block_id].get(field)
            for field in _MEANINGFUL_FIELDS
        )
    )

    if not changed_pairs:
        return False, "no block changes"

    if all(_is_travel_pair(old, new) for old, new in changed_pairs):
        return True, "travel-only block changes"

    if event_type == "time.event_ended":
        for old, new in changed_pairs:
            if _is_travel_pair(old, new):
                continue
            if old is None or new is None:
                return (
                    False,
                    "auto-apply denied: time.event_ended cannot add or remove non-TRAVEL blocks",
                )
            if any(
                old.get(field) != new.get(field)
                for field in _MEANINGFUL_FIELDS
                if field != "status"
            ):
                return (
                    False,
                    "auto-apply denied: time.event_ended only allows status change to COMPLETED",
                )
            if str(new.get("status") or "").upper() != "COMPLETED":
                return (
                    False,
                    "auto-apply denied: time.event_ended requires status COMPLETED",
                )
        return True, "event-ended completion status changes"

    if event_type in {"location.updated", "time.departure_window", "time.adherence_check"}:
        for old, new in changed_pairs:
            if _is_travel_pair(old, new):
                continue
            if old is None or new is None:
                return (
                    False,
                    "auto-apply denied: only SOFT timing/status changes and TRAVEL changes are allowed",
                )
            if _flexibility(old) != "SOFT" or _flexibility(new) != "SOFT":
                return (
                    False,
                    "auto-apply denied: only SOFT timing/status changes and TRAVEL changes are allowed (HARD denied)",
                )
            if any(
                old.get(field) != new.get(field)
                for field in _MEANINGFUL_FIELDS
                if field not in _SOFT_TIMING_FIELDS
            ):
                return (
                    False,
                    "auto-apply denied: SOFT blocks may only change start_time, end_time, or status",
                )
        return True, "soft timing/status and travel changes"

    if event_type == "notification.received":
        try:
            confidence = float(decision.get("confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0.0
        added_soft = 0
        for old, new in changed_pairs:
            if _is_travel_pair(old, new):
                continue
            if old is not None or new is None:
                return (
                    False,
                    "auto-apply denied: only TRAVEL changes or high-confidence SOFT additions are allowed",
                )
            if _flexibility(new) != "SOFT":
                return (
                    False,
                    "auto-apply denied: only TRAVEL changes or high-confidence SOFT additions are allowed",
                )
            if not all(
                str(new.get(field) or "").strip()
                for field in _SOFT_ADD_REQUIRED_FIELDS
            ):
                return (
                    False,
                    "auto-apply denied: new SOFT appointment requires title, location_name, start_time, and end_time",
                )
            added_soft += 1
        if added_soft == 0:
            return (
                False,
                "auto-apply denied: only TRAVEL changes or high-confidence SOFT additions are allowed",
            )
        if confidence < _SOFT_ADD_CONFIDENCE:
            return (
                False,
                "auto-apply denied: new SOFT appointment confidence below 0.9",
            )
        return True, "high-confidence SOFT appointment addition"

    return (
        False,
        f"auto-apply denied: event {event_type!r} only allows TRAVEL block changes",
    )


def _changed_pairs(
    before: Any, after: Any
) -> list[tuple[dict[str, Any] | None, dict[str, Any] | None]]:
    before_by_id = {
        str(block.get("id")): block
        for block in before or []
        if isinstance(block, dict) and block.get("id") is not None
    }
    after_by_id = {
        str(block.get("id")): block
        for block in after or []
        if isinstance(block, dict) and block.get("id") is not None
    }
    pairs: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = [
        (before_by_id.get(block_id), after_by_id.get(block_id))
        for block_id in before_by_id.keys() ^ after_by_id.keys()
    ]
    pairs.extend(
        (before_by_id[block_id], after_by_id[block_id])
        for block_id in before_by_id.keys() & after_by_id.keys()
        if any(
            before_by_id[block_id].get(field) != after_by_id[block_id].get(field)
            for field in _MEANINGFUL_FIELDS
        )
    )
    return pairs


def _hard_invariant_violation(decision: dict[str, Any]) -> str:
    """Invariants the decision model is never allowed to override."""
    pairs = _changed_pairs(decision.get("before_blocks"), decision.get("after_blocks"))
    for old, new in pairs:
        if old is not None and new is None:
            if _flexibility(old) != "TRAVEL":
                return "auto-apply denied: cannot remove a non-TRAVEL block automatically"
            continue
        if old is None and new is not None:
            if _flexibility(new) not in {"TRAVEL", "SOFT"}:
                return "auto-apply denied: cannot add a non-SOFT block automatically"
            if _flexibility(new) == "SOFT" and not all(
                str(new.get(field) or "").strip()
                for field in _SOFT_ADD_REQUIRED_FIELDS
            ):
                return "auto-apply denied: new SOFT appointment is missing required fields"
            continue
        if old is None or new is None:
            continue
        old_flex = _flexibility(old)
        new_flex = _flexibility(new)
        if "HARD" in {old_flex, new_flex} and any(
            old.get(field) != new.get(field) for field in _MEANINGFUL_FIELDS
        ):
            return "auto-apply denied: HARD schedule blocks require explicit approval"
        if (
            str(new.get("status") or "").upper() == "CANCELED"
            and str(old.get("status") or "").upper() != "CANCELED"
        ):
            return "auto-apply denied: cancellations require explicit approval"
        if (
            _flexibility(old) != "TRAVEL"
            and old.get("location_name") != new.get("location_name")
        ):
            return "auto-apply denied: location changes require explicit approval"
        if _flexibility(old) != "TRAVEL" and old.get("date") != new.get("date"):
            return "auto-apply denied: date changes require explicit approval"
    return ""


def _model_auto_apply(
    event_type: str, decision: dict[str, Any]
) -> tuple[bool, str]:
    """Ask OpenGateway's decision model whether an otherwise-denied diff is safe."""
    try:
        from backend.agent import decision_model, judgments
    except Exception:
        return False, ""
    if not decision_model.is_decision_model_enabled():
        return False, ""
    verdict = judgments.judge_auto_apply(event_type, decision)
    if not verdict:
        return False, ""
    safe = float(verdict.get("safe_to_apply") or 0.0)
    reversible = float(verdict.get("reversible") or 0.0)
    risk = str(verdict.get("risk") or "")
    risk_probability = float(verdict.get("risk_probability") or 0.0)
    model_name = str(verdict.get("model") or "sionic-ai/jev-omni")
    dangerous = risk == "DANGEROUS" and risk_probability >= 0.60
    if (
        not dangerous
        and safe >= judgments.AUTO_SAFE_MIN_PROB
        and reversible >= judgments.AUTO_REVERSIBLE_MIN_PROB
    ):
        return (
            True,
            f"decision_model({model_name}): safe={safe:.2f}, "
            f"reversible={reversible:.2f}, risk={risk or 'UNKNOWN'} p={risk_probability:.2f}",
        )
    return (
        False,
        f"decision_model({model_name}): risk={risk or 'UNKNOWN'} p={risk_probability:.2f}, "
        f"safe={safe:.2f}, reversible={reversible:.2f}",
    )


def evaluate_auto_apply(event_type: str, decision: dict[str, Any]) -> tuple[bool, str]:
    """Decide whether a proposed schedule diff is safe to apply without approval.

    Hard invariants (no HARD changes, removals, cancellations, or incomplete new
    blocks) stay in code.  Within those invariants, the decision model can
    approve SOFT/travel changes that the baseline allowlist would otherwise send
    to manual review.
    """
    allowed, reason = _deterministic_auto_apply(event_type, decision)
    if allowed:
        return allowed, reason
    try:
        from backend.agent import decision_model
    except Exception:
        return False, reason
    if not decision_model.is_decision_model_enabled():
        return False, reason
    invariant = _hard_invariant_violation(decision)
    if invariant:
        return False, invariant
    model_allowed, model_reason = _model_auto_apply(event_type, decision)
    if model_allowed:
        return True, model_reason
    if model_reason:
        return False, f"{reason} ({model_reason})"
    return False, reason
