"""Deterministic event-hook decision engine.

Orchestration (time triggers, claims, retries, policy gating, delivery) lives in
`backend.agent_core`; this module owns the deterministic hook decisions that the
hook agent falls back to or refines.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta
from typing import Any, Callable

from backend import adherence, db, routing, scheduler

_DECISION_BLOCK_FIELDS = (
    "date",
    "title",
    "start_time",
    "end_time",
    "flexibility",
    "location_name",
    "lat",
    "lng",
    "status",
    "related_room",
)


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(str(value)[:19].replace("Z", ""))


def _ceil_minutes(value: datetime, step: int = 5) -> datetime:
    rounded = value.replace(second=0, microsecond=0)
    if value.second or value.microsecond:
        rounded += timedelta(minutes=1)
    remainder = (rounded.hour * 60 + rounded.minute) % step
    if remainder:
        rounded += timedelta(minutes=step - remainder)
    return rounded


def _block_signature(block: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(block.get(field) for field in _DECISION_BLOCK_FIELDS)


def _schedule_changed(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> bool:
    left = {str(b.get("id")): _block_signature(b) for b in before if b.get("id")}
    right = {str(b.get("id")): _block_signature(b) for b in after if b.get("id")}
    return left != right


def _decision_payload(
    decision_type: str,
    *,
    reason: str,
    evidence: list[str],
    diff_summary: str = "",
    reply_draft: str = "",
    before_blocks: list[dict[str, Any]] | None = None,
    after_blocks: list[dict[str, Any]] | None = None,
    route_info: dict[str, Any] | None = None,
    confidence: float = 0.92,
) -> dict[str, Any]:
    requires = decision_type == "ACTION_PROPOSED"
    return {
        "decision_type": decision_type,
        "confidence": confidence,
        "reason": reason,
        "evidence": evidence,
        "diff_summary": diff_summary,
        "reply_draft": reply_draft,
        "route_info": route_info,
        "before_blocks": before_blocks or [],
        "after_blocks": after_blocks or [],
        "requires_approval": requires,
        "approval_status": "PENDING" if requires else "N/A",
    }


def _event_location(
    event: dict[str, Any], payload: dict[str, Any], now_str: str
) -> dict[str, Any]:
    if payload.get("lat") is not None:
        location = dict(payload)
        if not location.get("updated_at"):
            location["updated_at"] = str(event.get("created_at") or now_str)
        return location
    return db.get_device_location() or {}


def _hm_from_iso(value: Any) -> str:
    text = str(value or "")
    return text[11:16] if len(text) >= 16 else text


def _adherence_evidence(
    finding: dict[str, Any], payload: dict[str, Any] | None = None
) -> list[str]:
    payload = payload or {}
    evidence = [
        f"status={finding.get('status')}",
        f"phase={finding.get('phase')}",
    ]
    if payload.get("checkpoint"):
        evidence.append(f"checkpoint={payload.get('checkpoint')}")
    if finding.get("eta"):
        evidence.append(
            f"ETA {_hm_from_iso(finding.get('eta'))} · {int(finding.get('delay_minutes') or 0)}분 지연 예상"
        )
    if finding.get("distance_m") is not None:
        evidence.append(f"distance_m={round(float(finding['distance_m']))}")
    if finding.get("message"):
        evidence.append(str(finding["message"]))
    return evidence


def _adherence_replan_decision(
    event_type: str,
    before: list[dict[str, Any]],
    target: dict[str, Any],
    finding: dict[str, Any],
    preferred: str,
    buffer_minutes: int,
) -> dict[str, Any]:
    plan = finding.get("plan")
    origin_label = str(finding.get("origin_label") or "현재 위치")
    destination = str(finding.get("destination") or target.get("location_name") or "")
    if not plan:
        return _decision_payload(
            "NO_CHANGE",
            reason="현재 위치 기준 경로를 계산하지 못했습니다.",
            evidence=[f"{origin_label} → {destination}"],
        )
    working = copy.deepcopy(before)
    target_copy = next(
        (b for b in working if str(b.get("id")) == str(target.get("id"))), None
    )
    if target_copy is None:
        return _decision_payload(
            "NO_CHANGE",
            reason="대상 일정을 찾지 못했습니다.",
            evidence=[f"target={target.get('id')}"],
        )
    status = str(finding.get("status") or "")
    can_auto_shift = bool(finding.get("can_auto_shift"))
    if can_auto_shift:
        suggested_start = str(finding.get("suggested_start") or "")
        suggested_end = str(finding.get("suggested_end") or "")
        if suggested_start and suggested_end:
            target_copy["start_time"] = suggested_start
            target_copy["end_time"] = suggested_end
            new_day = suggested_start[:10]
            if new_day:
                target_copy["date"] = new_day
            target_copy["status"] = "DELAYED"
            target_copy["updated_at"] = db.now_iso()

    day = str(target_copy.get("date") or target_copy.get("start_time") or "")[:10]
    working = scheduler.auto_plan_day_travel(
        working,
        day=day,
        preferred_mode=preferred,
        buffer_minutes=buffer_minutes,
    )
    travel_id = f"blk_travel_{target_copy.get('id')}"
    working = [b for b in working if str(b.get("id")) != travel_id]
    plan_status = "TENTATIVE" if plan.get("is_tight") else "CONFIRMED"
    travel_block = {
        "id": travel_id,
        "date": day,
        "title": f"이동: {origin_label} → {destination}",
        "start_time": str(plan.get("start_at") or ""),
        "end_time": str(plan.get("end_at") or ""),
        "flexibility": "TRAVEL",
        "location_name": f"{origin_label} → {destination}",
        "lat": float(target_copy.get("lat") or 0.0),
        "lng": float(target_copy.get("lng") or 0.0),
        "status": plan_status,
        "related_room": str(target_copy.get("related_room") or ""),
        "travel_plan": plan,
        "updated_at": db.now_iso(),
    }
    working.append(travel_block)
    working = sorted(working, key=scheduler._sort_key)
    if not _schedule_changed(before, working):
        return _decision_payload(
            "NO_CHANGE",
            reason="이미 현재 상태가 반영되어 있습니다.",
            evidence=[f"status={status}", f"event={event_type}"],
        )

    evidence = [
        f"status={status}",
        f"phase={finding.get('phase')}",
        f"ETA {_hm_from_iso(finding.get('eta'))} · {int(finding.get('delay_minutes') or 0)}분 지연 예상",
        f"위치: {origin_label} → {destination}",
        f"경로: {plan.get('summary', '')}",
        f"이동 블록: {travel_block['start_time'][11:16]}~{travel_block['end_time'][11:16]} ({plan_status})",
    ]
    if can_auto_shift:
        evidence.append(
            "유연 일정 조정: "
            f"{_hm_from_iso(finding.get('suggested_start'))}~{_hm_from_iso(finding.get('suggested_end'))}"
        )
        reason = (
            f"{target.get('title')} 일정에 늦을 수 있어 시간을 조정하고 "
            "현재 위치 기준 동선을 다시 계산했습니다."
        )
    else:
        evidence.append("고정 약속 시간은 유지했어요.")
        reason = (
            f"{target.get('title')} 약속에 늦을 수 있지만 시간은 유지하고 "
            "현재 위치 기준 최적 동선을 다시 계산했습니다."
        )
    message = str(finding.get("message") or "")
    return _decision_payload(
        "ACTION_PROPOSED",
        reason=reason,
        evidence=evidence,
        diff_summary=message,
        reply_draft=message,
        route_info=plan,
        before_blocks=before,
        after_blocks=working,
        confidence=0.95,
    )


def _deterministic_hook_decision(
    event: dict[str, Any], now: datetime | None = None
) -> dict[str, Any]:
    event_type = str(event.get("event_type") or "")
    payload = event.get("payload") or {}
    now = (now or _now()).replace(microsecond=0)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%S")
    profile = db.get_active_profile() or {}
    preferred = routing.normalize_mode(profile.get("preferred_transport") or "TRANSIT")
    buffer_minutes = int(profile.get("buffer_minutes", 10) or 10)
    before = db.get_schedule()

    if event_type == "time.adherence_check":
        event_id = str(payload.get("event_id") or payload.get("block_id") or "")
        target = next((b for b in before if str(b.get("id")) == event_id), None)
        if target is None:
            return _decision_payload(
                "NO_CHANGE",
                reason="점검할 일정을 찾지 못했습니다.",
                evidence=[f"event_id={event_id}"],
            )
        if target.get("flexibility") == "TRAVEL" or target.get("status") in {
            "COMPLETED",
            "CANCELED",
        }:
            return _decision_payload(
                "NO_CHANGE",
                reason="조정 대상 일정이 없습니다.",
                evidence=[f"target={target.get('id')}"],
            )
        location = _event_location(event, payload, now_str)
        finding = adherence.evaluate_event_adherence(
            target, before, location, now, profile=profile
        )
        status = str(finding.get("status") or "")
        if status in {"AT_RISK", "LATE"}:
            return _adherence_replan_decision(
                event_type, before, target, finding, preferred, buffer_minutes
            )
        reasons = {
            "ON_TRACK": "일정을 정시에 지킬 수 있어 변경하지 않습니다.",
            "ARRIVED": "이미 약속 장소에 도착해 변경하지 않습니다.",
            "ATTENDED": "일정 장소에 도착했던 것으로 확인되어 변경하지 않습니다.",
            "STALE_LOCATION": "현재 위치 정보가 오래되어 일정 준수 여부를 확인하지 않습니다.",
            "UNKNOWN": "현재 위치나 일정 장소 정보가 부족해 일정 준수 여부를 확인할 수 없습니다.",
        }
        return _decision_payload(
            "NO_CHANGE",
            reason=reasons.get(status, "일정 준수 점검 결과 조치가 필요하지 않습니다."),
            evidence=_adherence_evidence(finding, payload),
        )

    if event_type == "time.event_ended":
        event_id = str(payload.get("event_id") or payload.get("block_id") or "")
        target = next((b for b in before if str(b.get("id")) == event_id), None)
        if target is None or target.get("flexibility") == "TRAVEL":
            return _decision_payload(
                "NO_CHANGE",
                reason="종료 처리할 일정을 찾지 못했습니다.",
                evidence=[f"event_id={event_id}"],
            )
        if target.get("status") in {"COMPLETED", "CANCELED"}:
            return _decision_payload(
                "NO_CHANGE",
                reason=f"{target.get('title')} 일정은 이미 종료 처리되었습니다.",
                evidence=[f"status={target.get('status')}"],
            )
        location = db.get_device_location() or {}
        if location:
            finding = adherence.evaluate_event_adherence(
                target, before, location, now, profile=profile
            )
            if (
                finding.get("status") == "MISSED"
                and finding.get("location_fresh")
                and not finding.get("at_destination")
            ):
                destination = str(finding.get("destination") or target.get("location_name") or "")
                distance = finding.get("distance_m")
                evidence = [
                    f"현재 위치: {finding.get('origin_label')} ({location.get('updated_at') or ''})",
                    f"약속 장소: {destination}"
                    + (f" · 거리 {round(float(distance))}m" if distance is not None else ""),
                    f"status={finding.get('status')} phase={finding.get('phase')}",
                ]
                return _decision_payload(
                    "HOLD",
                    reason="일정에 참석하지 못한 것으로 보입니다.",
                    evidence=evidence,
                    reply_draft=(
                        f"{target.get('title')} 약속 장소({destination})에 도착하지 못한 것 같아요. "
                        "이미 끝난 일정을 완료 처리할까요, 아니면 취소할까요?"
                    ),
                )
        after = [
            {**b, "status": "COMPLETED", "updated_at": db.now_iso()}
            if str(b.get("id")) == event_id
            else dict(b)
            for b in before
        ]
        end_hm = str(target.get("end_time") or "")[11:16]
        diff = f"{target.get('title')} 일정 종료 처리 · {end_hm}"
        return _decision_payload(
            "ACTION_PROPOSED",
            reason=f"일정 종료 시각({end_hm})이 지나 완료 상태로 갱신합니다.",
            evidence=[f"현재 시각 {now.strftime('%H:%M')}", f"{target.get('title')} 종료 {end_hm}"],
            diff_summary=diff,
            reply_draft=f"{target.get('title')} 일정이 끝나 완료로 정리했어요.",
            before_blocks=before,
            after_blocks=after,
        )

    if event_type == "external.hook":
        target_id = str(payload.get("target_event_id") or payload.get("cancel_event_id") or "")
        target = next((b for b in before if str(b.get("id")) == target_id), None)
        if target is not None and payload.get("cancel_event_id"):
            after = [
                {**b, "status": "CANCELED", "updated_at": db.now_iso()}
                if str(b.get("id")) == target_id
                else dict(b)
                for b in before
                if b.get("id") != f"blk_travel_{target_id}"
            ]
            diff = f"{target.get('title')} 일정 취소 처리"
            return _decision_payload(
                "ACTION_PROPOSED",
                reason="외부 훅에서 일정 취소를 요청했습니다.",
                evidence=[f"hook payload: {json.dumps(payload, ensure_ascii=False)[:300]}"],
                diff_summary=diff,
                before_blocks=before,
                after_blocks=after,
            )
        if target is not None and (payload.get("new_start") or payload.get("new_location")):
            date_str = str(target.get("date") or target.get("start_time") or "")[:10]
            new_start = _normalize_event_dt(str(payload.get("new_start") or target.get("start_time")), date_str)
            new_end = _normalize_event_dt(
                str(payload.get("new_end") or ""),
                date_str,
            ) if payload.get("new_end") else None
            if new_end is None:
                old_dur = _parse_dt(str(target.get("end_time"))) - _parse_dt(str(target.get("start_time")))
                new_end = (_parse_dt(new_start) + old_dur).strftime("%Y-%m-%dT%H:%M:%S")
            new_location = str(payload.get("new_location") or target.get("location_name") or "")
            prev_loc = _previous_location(before, str(target.get("id")), new_start)
            route = routing.calculate_naver_route(prev_loc, new_location, preferred)
            sim = scheduler.simulate_reschedule(
                schedule_blocks=before,
                target_event_id=str(target.get("id")),
                new_start=new_start,
                new_end=new_end,
                new_location=new_location,
                travel_minutes=int(route.get("duration_minutes") or 15),
                buffer_minutes=buffer_minutes,
                protect_workout_same_day=bool(profile.get("protect_workout_same_day", True)),
                transport_mode=preferred,
            )
            if _schedule_changed(before, sim.get("after_blocks") or []):
                return _decision_payload(
                    "ACTION_PROPOSED",
                    reason="외부 훅의 구조화된 일정 변경 요청을 반영했습니다.",
                    evidence=[f"외부 훅 payload: {json.dumps(payload, ensure_ascii=False)[:400]}"],
                    diff_summary=str(sim.get("diff_summary") or ""),
                    route_info=route,
                    before_blocks=before,
                    after_blocks=sim.get("after_blocks") or [],
                )
            return _decision_payload(
                "NO_CHANGE",
                reason="외부 훅 변경 요청이 현재 시간표와 동일합니다.",
                evidence=[f"외부 훅 payload: {json.dumps(payload, ensure_ascii=False)[:300]}"],
            )
        return _decision_payload(
            "NO_CHANGE",
            reason="자유 형식 외부 훅은 AI 훅 에이전트가 해석합니다.",
            evidence=[f"외부 훅 payload: {json.dumps(payload, ensure_ascii=False)[:300]}"],
        )

    if event_type in {"location.updated", "time.departure_window"}:
        location = _event_location(event, payload, now_str)
        target = None
        if payload.get("event_id"):
            target = next(
                (b for b in before if str(b.get("id")) == str(payload.get("event_id"))),
                None,
            )
            if target is None:
                return _decision_payload(
                    "NO_CHANGE",
                    reason="조정 대상 일정이 없습니다.",
                    evidence=[f"target={payload.get('event_id')}"],
                )
        else:
            findings = adherence.evaluate_schedule_adherence(
                before, location, now, profile=profile, horizon_hours=4.0
            )
            picked = adherence.pick_adherence_target(findings)
            if picked is not None:
                target = next(
                    (
                        b
                        for b in before
                        if str(b.get("id")) == str(picked.get("block_id"))
                    ),
                    None,
                )
            if target is None:
                return _decision_payload(
                    "NO_CHANGE",
                    reason="4시간 내 예정된 일정이 없어 위치 기반 동선을 조정하지 않습니다.",
                    evidence=["upcoming_events=0"],
                )
        if target.get("flexibility") == "TRAVEL" or target.get("status") in {"COMPLETED", "CANCELED"}:
            return _decision_payload(
                "NO_CHANGE",
                reason="조정 대상 일정이 없습니다.",
                evidence=[f"target={target.get('id')}"],
            )

        if location.get("lat") is None or location.get("lng") is None:
            return _decision_payload(
                "NO_CHANGE",
                reason="현재 위치 정보가 없어 위치 기반 동선을 다시 계산하지 않습니다.",
                evidence=["user_location=None"],
            )
        finding = adherence.evaluate_event_adherence(
            target, before, location, now, profile=profile
        )
        status = str(finding.get("status") or "")
        origin_label = (
            str(finding.get("origin_label") or location.get("label") or "").strip()
            or "현재 위치"
        )
        destination = str(finding.get("destination") or target.get("location_name") or "").strip()
        if status == "STALE_LOCATION":
            age = adherence.location_age_minutes(location, now)
            return _decision_payload(
                "NO_CHANGE",
                reason="현재 위치 정보가 오래되어 위치 기반 동선을 다시 계산하지 않습니다.",
                evidence=[
                    f"location_updated_at={location.get('updated_at') or ''}",
                    f"age_minutes={round(age, 1) if age is not None else 'unknown'}",
                ],
            )
        if status == "UNKNOWN":
            return _decision_payload(
                "NO_CHANGE",
                reason="현재 위치나 일정 장소 정보가 부족해 동선을 조정하지 않습니다.",
                evidence=[f"target={target.get('id')}", f"destination={destination or 'unknown'}"],
            )
        if finding.get("at_destination"):
            return _decision_payload(
                "NO_CHANGE",
                reason="현재 위치가 다음 일정 장소와 같아 이동 블록을 조정할 필요가 없습니다.",
                evidence=[f"현재 위치: {origin_label}", f"다음 일정: {destination}"],
            )
        if status in {"AT_RISK", "LATE"}:
            return _adherence_replan_decision(
                event_type, before, target, finding, preferred, buffer_minutes
            )
        if status != "ON_TRACK":
            return _decision_payload(
                "NO_CHANGE",
                reason="이미 종료된 일정은 위치 기반 동선을 조정하지 않습니다.",
                evidence=[f"status={status}", f"target={target.get('id')}"],
            )

        target_start = _parse_dt(str(target.get("start_time")))
        working = copy.deepcopy(before)
        target_copy = next((b for b in working if str(b.get("id")) == str(target.get("id"))), None)
        if target_copy is None:
            return _decision_payload(
                "NO_CHANGE",
                reason="대상 일정을 찾지 못했습니다.",
                evidence=[f"target={target.get('id')}"],
            )
        shifted = False
        pseudo_prev = {
            "location_name": origin_label,
            "start_time": now_str,
            "end_time": now_str,
        }
        built = scheduler._build_travel_plan(
            pseudo_prev,
            target_copy,
            now,
            target_start,
            preferred_mode=preferred,
            buffer_minutes=buffer_minutes,
        )
        if built is None:
            return _decision_payload(
                "NO_CHANGE",
                reason="현재 위치 기준 경로를 계산하지 못했습니다.",
                evidence=[f"{origin_label} → {destination}"],
            )
        plan, plan_status = built
        plan_end = _parse_dt(str(plan.get("end_at") or now_str))
        shift_note = ""
        if plan_end > target_start and target_copy.get("flexibility") == "SOFT":
            new_start = _ceil_minutes(plan_end, 5)
            old_dur = _parse_dt(str(target_copy.get("end_time"))) - _parse_dt(str(target_copy.get("start_time")))
            new_end = new_start + old_dur
            shift_note = (
                f" {target_copy.get('title')} 일정을 "
                f"{target_start.strftime('%H:%M')} → {new_start.strftime('%H:%M')}로 옮겼습니다."
            )
            target_copy["start_time"] = new_start.strftime("%Y-%m-%dT%H:%M:%S")
            target_copy["end_time"] = new_end.strftime("%Y-%m-%dT%H:%M:%S")
            target_copy["status"] = "DELAYED"
            target_copy["updated_at"] = db.now_iso()
            shifted = True

        day = str(target_copy.get("date") or target_copy.get("start_time") or "")[:10]
        working = scheduler.auto_plan_day_travel(
            working,
            day=day,
            preferred_mode=preferred,
            buffer_minutes=buffer_minutes,
        )
        travel_id = f"blk_travel_{target_copy.get('id')}"
        working = [b for b in working if str(b.get("id")) != travel_id]
        travel_block = {
            "id": travel_id,
            "date": day,
            "title": f"이동: {origin_label} → {destination}",
            "start_time": str(plan.get("start_at") or now_str),
            "end_time": str(plan.get("end_at") or now_str),
            "flexibility": "TRAVEL",
            "location_name": f"{origin_label} → {destination}",
            "lat": float(target_copy.get("lat") or 0.0),
            "lng": float(target_copy.get("lng") or 0.0),
            "status": plan_status,
            "related_room": "",
            "travel_plan": plan,
            "updated_at": db.now_iso(),
        }
        working.append(travel_block)
        working = sorted(working, key=scheduler._sort_key)
        if not _schedule_changed(before, working) and not shifted:
            return _decision_payload(
                "NO_CHANGE",
                reason="현재 위치 기준 이동 블록이 이미 최신 상태입니다.",
                evidence=[f"{origin_label} → {destination} · {plan.get('summary', '')}"],
            )

        start_hm = str(travel_block.get("start_time") or "")[11:16]
        end_hm = str(travel_block.get("end_time") or "")[11:16]
        diff = (
            f"현재 위치({origin_label}) 기준 자동 동선 갱신: "
            f"{start_hm}~{end_hm} {plan.get('summary') or destination}.{shift_note}"
        ).strip()
        return _decision_payload(
            "ACTION_PROPOSED",
            reason=(
                "현재 위치가 바뀌어 다음 일정까지의 실제 경로로 이동 블록을 다시 계산했습니다."
                if event_type == "location.updated"
                else "다음 일정 출발 시간이 가까워져 현재 위치 기준으로 동선을 점검했습니다."
            ),
            evidence=[
                f"현재 위치: {origin_label}",
                f"대상 일정: {target_copy.get('title')} ({target_copy.get('start_time', '')[11:16]}, {destination})",
                f"경로: {plan.get('summary', '')}",
            ],
            diff_summary=diff,
            reply_draft=(
                f"현재 위치 기준으로 {target_copy.get('title')} 가는 길을 다시 맞췄어요. "
                f"{start_hm}~{end_hm} ({plan.get('summary', '')})"
            ),
            route_info=plan,
            before_blocks=before,
            after_blocks=working,
        )

    if event_type in {"schedule.changed", "time.review", "time.day_start"}:
        days: set[str] = set()
        if payload.get("day"):
            days.add(str(payload.get("day")))
        elif payload.get("date"):
            days.add(str(payload.get("date")))
        else:
            days.add(now.strftime("%Y-%m-%d"))
        working = copy.deepcopy(before)
        for day in sorted(days):
            working = scheduler.auto_plan_day_travel(
                working,
                day=day,
                preferred_mode=preferred,
                buffer_minutes=buffer_minutes,
            )
        if _schedule_changed(before, working):
            return _decision_payload(
                "ACTION_PROPOSED",
                reason="일정 변경에 맞춰 자동 이동 블록을 재계산했습니다.",
                evidence=[f"event={event_type}", f"days={sorted(days)}"],
                diff_summary="일정 변경에 맞춰 자동 이동 동선을 다시 계산했습니다.",
                before_blocks=before,
                after_blocks=working,
            )
        return _decision_payload(
            "NO_CHANGE",
            reason="이동 블록을 포함해 시간표가 이미 최신 상태입니다.",
            evidence=[f"event={event_type}", f"days={sorted(days)}"],
        )

    return _decision_payload(
        "SILENT",
        reason=f"처리할 일정 변경이 없는 이벤트({event_type})입니다.",
        evidence=[],
    )


def _normalize_event_dt(value: str, date_str: str) -> str:
    raw = str(value or "").strip()
    if "T" in raw:
        return raw[:19]
    if ":" in raw:
        parts = raw.split(":")
        return f"{date_str}T{parts[0].zfill(2)}:{parts[1][:2].zfill(2)}:00"
    return f"{date_str}T00:00:00"


def _previous_location(
    blocks: list[dict[str, Any]], target_id: str, target_start: str
) -> str:
    prev = [
        b
        for b in blocks
        if b.get("id") != target_id
        and b.get("flexibility") != "TRAVEL"
        and str(b.get("start_time") or "") < target_start
    ]
    if not prev:
        return "현재 위치"
    prev.sort(key=lambda b: str(b.get("end_time") or ""))
    return str(prev[-1].get("location_name") or "현재 위치")


def deterministic_hook_candidate(
    event: dict[str, Any], now: datetime | None = None
) -> dict[str, Any]:
    return _deterministic_hook_decision(event, now=now)


def evaluate_time_hooks(now: datetime | None = None) -> list[dict[str, Any]]:
    """Convert due time-based conditions into durable hook events."""
    from backend.agent_core import triggers

    return triggers.evaluate_time_hooks(now if now is not None else _now())


def run_cycle(
    approve_fn: Callable[..., dict[str, Any]] | None = None,
    *,
    max_events: int = 3,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate time hooks and process pending hook events for the current user."""
    from backend.agent_core import pipeline

    current = (now or _now()).replace(microsecond=0)
    return pipeline.run_hook_cycle(approve_fn, max_events=max_events, now=current)
