"""Notification lane: ingest, toss parsing, agent decision, and delivery glue."""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any, Callable

from backend import db, hooks_store, policy, room_memory
from backend.agent import appointment_nlu, judgments

LOGGER = logging.getLogger("pulseroute.notifications")

_NOISE_TEXT_RE = re.compile(
    r"^(?:[ㅋㅎㅠㅜㅇㅋㅁㅊ!?.~\s]+|ㅇㅇ+|"
    r"사진|동영상|이모티콘|스티커|음성|"
    r"사진을 보냈습니다|동영상을 보냈습니다|이모티콘을 보냈습니다|"
    r"사진이 도착했습니다|동영상이 도착했습니다|이모티콘이 도착했습니다)$"
)
_SOLID_MEDIA_TEXTS = {
    "사진",
    "동영상",
    "이모티콘",
    "스티커",
    "음성",
    "사진을 보냈습니다",
    "동영상을 보냈습니다",
    "이모티콘을 보냈습니다",
    "사진이 도착했습니다",
    "동영상이 도착했습니다",
    "이모티콘이 도착했습니다",
}
_APPOINTMENT_HINT_RE = re.compile(
    r"(오늘|금일|내일|낼|모레|모래|글피|이따|주말|이번\s*주|다음\s*주|담주|차주|"
    r"월요일|화요일|수요일|목요일|금요일|토요일|일요일|월욜|화욜|수욜|목욜|금욜|토욜|일욜|"
    r"\d{1,2}\s*시|\d{1,2}:\d{2}|여섯\s*시|다섯\s*시|일곱\s*시|세\s*시|두\s*시|한\s*시|"
    r"약속|보기로|만나기로|만나|모이|회의|미팅|점심|저녁|아침|오전|오후|새벽|밤|낮|"
    r"출발|도착|역|터미널|식당|카페|병원|학교|강의|수업|보자|볼까|갈래|갈게|와줘|"
    r"늦게|늦어|바꿀|바꿔|변경|옮기|미뤄|맞출|취소|교보문고|스타벅스|강남|"
    r"가능해|괜찮|어때|될까|시간\s*돼)"
)


def classify_notification_noise(notification: dict[str, Any]) -> str:
    """Cheap deterministic pre-triage for obviously non-actionable pings."""
    text = str(notification.get("text") or "").strip()
    if not text:
        return "빈 알림"
    if text in _SOLID_MEDIA_TEXTS:
        return "미디어·이모티콘 알림"
    if len(text) <= 12 and _NOISE_TEXT_RE.match(text):
        return "의미 없는 짧은 반응"
    if len(text) <= 3 and not _APPOINTMENT_HINT_RE.search(text):
        return "일정과 무관한 초단문"
    return ""


def _recent_room_has_appointment_context(notification: dict[str, Any]) -> bool:
    """True when an earlier message in this room may still be awaiting an answer."""
    room = str(notification.get("room_title") or "").strip()
    current_id = str(notification.get("id") or "")
    try:
        rows = db.get_notifications(limit=8, room_title=room or None)
    except Exception:
        return False
    for row in rows:
        if current_id and str(row.get("id") or "") == current_id:
            continue
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        if (
            _APPOINTMENT_HINT_RE.search(text)
            or appointment_nlu.has_appointment_cue(text)
            or appointment_nlu.has_reschedule_cue(text)
        ):
            return True
        try:
            if appointment_nlu.extract_place(text):
                return True
            time_info = appointment_nlu.parse_time(text, db.today_str())
            if time_info.get("has_time") or time_info.get("meridiem_hint"):
                return True
        except Exception:
            continue
    return False


def _silent_precheck_decision(
    notification: dict[str, Any], reason: str, evidence: str
) -> dict[str, Any]:
    record = {
        "id": f"dec_{uuid.uuid4().hex[:10]}",
        "notification_id": notification.get("id", ""),
        "decision_type": "SILENT",
        "confidence": 0.99,
        "reason": reason,
        "evidence": [evidence],
        "tool_calls": [],
        "route_info": None,
        "before_blocks": [],
        "after_blocks": [],
        "diff_summary": "",
        "reply_draft": "",
        "requires_approval": False,
        "approval_status": "N/A",
        "reject_reason": "",
        "trace_file_path": "",
    }
    return db.save_decision(record)


def _judge_notification_precheck(
    notification: dict[str, Any],
) -> dict[str, Any] | None:
    """Ask the decision model whether this notification is actionable."""
    room = str(notification.get("room_title") or "").strip()
    current_id = str(notification.get("id") or "")
    recent: list[dict[str, Any]] = []
    relationship: dict[str, Any] = {}
    try:
        rows = db.get_notifications(limit=10, room_title=room or None)
        recent = [
            row
            for row in rows
            if str(row.get("id") or "") != current_id
        ][-8:]
    except Exception:
        recent = []
    try:
        archive = room_memory.get_room(room, limit=8, sync_from_db=False) if room else None
        if isinstance(archive, dict):
            relationship = archive.get("relationship") or {}
            if not recent:
                recent = list(archive.get("messages") or [])[-8:]
    except Exception:
        relationship = {}
    try:
        schedule = db.get_schedule(date=db.today_str())
    except Exception:
        schedule = []
    return judgments.judge_notification(
        notification,
        recent_messages=recent,
        schedule=schedule,
        relationship=relationship,
        today=db.today_str(),
        now=db.now_iso(),
    )


def _precheck_notification(
    notification: dict[str, Any], *, source: str
) -> dict[str, Any] | None:
    """Return a persisted SILENT decision without an LLM call, or None to continue."""
    duplicate_id = db.find_recent_duplicate_notification(
        str(notification.get("room_title") or ""),
        str(notification.get("text") or ""),
        within_seconds=60,
        exclude_id=str(notification.get("id") or ""),
    )
    noise_reason = ""
    evidence = ""
    if duplicate_id:
        noise_reason = "같은 알림이 60초 안에 반복되어 중복 분석을 생략했습니다."
        evidence = f"prefilter=duplicate:{duplicate_id}"
    else:
        text = str(notification.get("text") or "").strip()
        judgment = _judge_notification_precheck(notification) if text else None
        if judgment is not None:
            # Live decision model replaces keyword noise heuristics.
            if judgments.is_silent_intent(judgment):
                intent = str(judgment.get("intent") or "NOISE")
                noise_reason = (
                    f"판단 모델({judgment.get('model') or 'decider-4b'})이 "
                    "사용자에게 향한 일정이 아니라고 판단해 조용히 넘겼습니다 "
                    f"(intent={intent}, p={judgment.get('intent_probability')})."
                )
                evidence = (
                    f"decision_model={intent}:"
                    f"{judgment.get('intent_probability')}:"
                    f"directed={judgment.get('directed_to_user')}"
                )
        elif not text:
            noise_reason = "빈 알림으로 판단해 조용히 넘겼습니다."
            evidence = "prefilter=noise"
        elif text in _SOLID_MEDIA_TEXTS:
            noise_reason = "미디어·이모티콘 알림으로 판단해 조용히 넘겼습니다."
            evidence = "prefilter=noise"
        elif not _recent_room_has_appointment_context(notification):
            noise = classify_notification_noise(notification)
            if noise:
                noise_reason = f"{noise}으로 판단해 조용히 넘겼습니다."
                evidence = "prefilter=noise"

    if not noise_reason:
        return None
    decision = _silent_precheck_decision(notification, noise_reason, evidence)
    hooks_store.log_hook_event(
        "notification.received",
        payload={
            "notification_id": notification.get("id", ""),
            "room_title": notification.get("room_title", ""),
        },
        source=source,
        status="SKIPPED",
        decision_id=decision.get("id", ""),
        result_summary=noise_reason,
    )
    return decision


def parse_toss_notification(
    text: str,
    sender: str = "",
    room_title: str = "",
) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    is_toss = any(
        k in f"{sender} {room_title} {raw}"
        for k in ("토스", "toss", "원 결제", "원 입금", "원 출금", "정산")
    )
    if not is_toss:
        return None

    amt_match = re.search(r"([0-9][0-9,]*)\s*원", raw)
    amount = int(amt_match.group(1).replace(",", "")) if amt_match else 0

    tx_type = "결제"
    if "입금" in raw or "받" in raw:
        tx_type = "입금"
    elif "송금" in raw or "이체" in raw or "출금" in raw:
        tx_type = "송금"
    elif "정산" in raw:
        tx_type = "정산"

    cleaned = re.sub(r"\[[^\]]+\]", " ", raw)
    cleaned = re.sub(r"[0-9][0-9,]*\s*원", " ", cleaned)
    for stop in ("결제", "승인", "입금", "출금", "송금", "정산", "완료", "토스", "에서"):
        cleaned = cleaned.replace(stop, " ")
    merchant = " ".join(cleaned.split()).strip(" ·,-") or "토스 거래"
    if len(merchant) > 24:
        merchant = merchant[:24].rstrip()

    place_hint = ""
    for area in ("신부동", "두정동", "천안역", "터미널", "캠퍼스", "스타벅스"):
        if area in raw:
            place_hint = area
            break

    return {
        "merchant": merchant,
        "amount": amount,
        "tx_type": tx_type,
        "place_hint": place_hint,
        "raw_text": raw,
    }


def process_notification(
    payload: dict[str, Any],
    *,
    approve_fn: Callable[[str], dict[str, Any]],
    auto_apply: bool | None = None,
) -> dict[str, Any]:
    """Ingest one notification end-to-end and return the persisted decision."""
    from backend.agent.deep_agent import run_notification_agent

    timestamp = str(payload.get("timestamp") or "")
    if timestamp and timestamp[:10] != db.today_str() and "오늘" in str(payload.get("text") or ""):
        payload = {**payload, "timestamp": f"{db.today_str()}T{timestamp[11:19]}"}
    # Claim the notification before the slow agent call so a concurrent
    # background tick cannot process the same notification again.
    notif = db.save_notification({**payload, "processed": True})
    try:
        room_memory.archive_notification(notif)
    except Exception as exc:
        LOGGER.warning("chat room archive failed: %s", exc)
    hhmm = notif["timestamp"][11:16] if len(notif["timestamp"]) >= 16 else db.now_iso()[11:16]

    if "toss-notif" in db.get_installed_plugins():
        parsed_toss = parse_toss_notification(
            str(payload.get("text") or ""),
            sender=str(payload.get("sender") or ""),
            room_title=str(payload.get("room_title") or ""),
        )
        if parsed_toss:
            db.save_toss_record(parsed_toss)
            amt_val = int(parsed_toss.get("amount") or 0)
            if amt_val >= 3000 and "결제" in str(parsed_toss.get("tx_type") or ""):
                merch = str(parsed_toss.get("merchant") or "매장").strip()
                half = amt_val // 2
                third = amt_val // 3
                settle_msg = (
                    f"방금 **{merch}**에서 **{amt_val:,}원** 결제하신 내역을 확인했어요! 💸\n"
                    f"일행과 정산하실까요? (2명 `각 {half:,}원` · 3명 `각 {third:,}원`)\n"
                    f"복사용: `[정산] {merch} 총 {amt_val:,}원 (2명 기준 1인 {half:,}원)`"
                )
                db.save_chat_message(role="assistant", content=settle_msg)

    prechecked = _precheck_notification(notif, source="notification")
    if prechecked is not None:
        return prechecked

    decision = run_notification_agent(notif)

    if decision["decision_type"] == "HOLD":
        prior_hold = db.find_recent_hold_in_room(
            str(notif.get("room_title") or ""),
            within_seconds=180,
            exclude_decision_id=str(decision.get("id") or ""),
        )
        if prior_hold:
            prior_decision = db.get_decision(prior_hold) or {}
            same_question = (
                str(prior_decision.get("reason") or "") == str(decision.get("reason") or "")
                or str(prior_decision.get("diff_summary") or "")
                == str(decision.get("diff_summary") or "")
            )
            # A follow-up answer can resolve one missing field and reveal the
            # next one (AM/PM -> venue). Only suppress an identical question.
            if same_question:
                db.update_decision_status(
                    str(decision.get("id") or ""),
                    "IGNORED",
                    "같은 방에 이미 확인 대기 중인 질문이 있어 중복 질문을 억제했습니다.",
                )
                hooks_store.log_hook_event(
                    "notification.received",
                    payload={
                        "notification_id": notif.get("id", ""),
                        "room_title": notif.get("room_title", ""),
                    },
                    source="notification",
                    status="SKIPPED",
                    decision_id=str(decision.get("id") or ""),
                    result_summary=f"중복 HOLD 억제 (원본 {prior_hold})",
                )
                return {
                    **decision,
                    "decision_type": "SILENT",
                    "approval_status": "IGNORED",
                    "original_decision_type": "HOLD",
                    "reason": "같은 방에 이미 확인 대기 중인 질문이 있어 중복 질문을 생략했습니다.",
                    "reply_draft": "",
                }

    if decision["decision_type"] == "SILENT":
        hooks_store.log_hook_event(
            "notification.received",
            payload={"notification_id": notif["id"], "room_title": notif["room_title"]},
            source="notification",
            status="SKIPPED",
            decision_id=decision.get("id", ""),
            result_summary=decision.get("reason", ""),
        )
        return decision

    auto_applied = False
    auto_apply_reason = ""
    if decision["decision_type"] == "ACTION_PROPOSED":
        cfg = hooks_store.get_automation_config()
        should_auto = (
            bool(auto_apply)
            if auto_apply is not None
            else bool(cfg.get("enabled", True) and cfg.get("auto_apply", True))
        )
        if should_auto:
            policy_allowed, auto_apply_reason = policy.evaluate_auto_apply(
                "notification.received", decision
            )
            if policy_allowed:
                try:
                    decision = approve_fn(decision["id"])
                    auto_applied = True
                except Exception as exc:
                    LOGGER.warning("notification auto-apply failed: %s", exc)

    db.save_chat_message(
        role="system_event",
        content=f"{hhmm} 알림 수신 · {notif['room_title']}",
    )

    hooks_store.log_hook_event(
        "notification.received",
        payload={"notification_id": notif["id"], "room_title": notif["room_title"]},
        source="notification",
        status="APPLIED" if auto_applied else "DONE",
        decision_id=decision.get("id", ""),
        result_summary=(
            ("자동 반영 · " if auto_applied else "")
            + (f"자동 반영 보류 ({auto_apply_reason}) · " if auto_apply_reason and not auto_applied else "")
            + str(decision.get("diff_summary") or decision.get("reason") or "")
        ),
    )

    if decision["decision_type"] == "ACTION_PROPOSED" and not auto_applied:
        summary = decision.get("diff_summary") or decision.get("reason") or "일정 조율 제안이 도착했어요."
        blocks = db.get_schedule()
        prev_blk = None
        for b in blocks:
            if b.get("flexibility") != "TRAVEL" and b.get("id") != "blk_dinner":
                prev_blk = b
                break
        follow_q = (
            f"혹시 그 앞의 **{prev_blk['title']}**({prev_blk['start_time'][11:16]}~{prev_blk['end_time'][11:16]})은 제시간에 끝날 것 같나요, 아니면 몇 시간 정도 더 길어질 수도 있나요?"
            if prev_blk
            else "예상 소요 시간이나 꼭 지키고 싶은 조건이 있으면 알려주세요. 바로 반영해서 다시 맞춰드릴게요."
        )
        content = (
            f"{notif['sender']}님한테서 일정 관련 알림이 왔어요."
            f"\n\n---\n\n{summary}"
            f"\n\n---\n\n{follow_q}"
        )
        db.save_chat_message(
            role="assistant",
            content=content,
            tool_events=decision.get("tool_calls", []),
            attached_decision_id=decision["id"],
            thought=str(decision.get("reason") or ""),
        )
    elif decision["decision_type"] == "HOLD":
        reason = decision.get("reason") or "시간이나 장소가 아직 불명확해요."
        content = (
            f"{notif['sender']}님한테서 연락이 왔는데 확인이 조금 필요해 보여요."
            f"\n\n---\n\n{reason}"
            f"\n\n---\n\n아래 답장 초안으로 먼저 물어볼까요?"
        )
        db.save_chat_message(
            role="assistant",
            content=content,
            tool_events=decision.get("tool_calls", []),
            attached_decision_id=decision["id"],
            thought=str(reason or decision.get("reason") or ""),
        )
    elif decision["decision_type"] == "NO_CHANGE":
        db.save_chat_message(
            role="system_event",
            content=f"변경 없음 · {decision.get('reason', '')}",
            attached_decision_id=decision["id"],
        )

    return decision


def process_unprocessed_notifications(
    approve_fn: Callable[[str], dict[str, Any]],
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Process notifications saved without going through ``process_notification``."""
    from backend.agent.deep_agent import run_notification_agent

    unprocessed = [n for n in db.get_notifications(limit=20) if not n.get("processed")]
    alerts: list[dict[str, Any]] = []
    auto_cfg = hooks_store.get_automation_config()
    for notif in unprocessed[:limit]:
        db.mark_notification_processed(notif["id"])
        try:
            room_memory.archive_notification(notif)
        except Exception as exc:
            LOGGER.warning("chat room archive failed: %s", exc)
        prechecked = _precheck_notification(notif, source="background.tick")
        if prechecked is not None:
            continue
        dec = run_notification_agent(notif)
        auto_applied = False
        if (
            dec.get("decision_type") == "ACTION_PROPOSED"
            and dec.get("approval_status") == "PENDING"
            and auto_cfg.get("enabled", True)
            and auto_cfg.get("auto_apply", True)
        ):
            policy_allowed, policy_reason = policy.evaluate_auto_apply(
                "notification.received", dec
            )
            if policy_allowed:
                try:
                    dec = approve_fn(dec["id"]) or dec
                    auto_applied = True
                except Exception as exc:
                    LOGGER.warning("background notification auto-apply failed: %s", exc)
            else:
                dec["auto_apply_denied_reason"] = policy_reason
        hooks_store.log_hook_event(
            "notification.received",
            payload={"notification_id": notif.get("id"), "room_title": notif.get("room_title", "")},
            source="background.tick",
            status="APPLIED" if auto_applied else ("SKIPPED" if dec.get("decision_type") == "SILENT" else "DONE"),
            decision_id=dec.get("id", ""),
            result_summary=(
                ("자동 반영 · " if auto_applied else "")
                + (f"자동 반영 보류 ({dec.get('auto_apply_denied_reason')}) · " if dec.get("auto_apply_denied_reason") else "")
                + str(dec.get("diff_summary") or dec.get("reason") or "")
            ),
        )
        if dec.get("decision_type") in ("ACTION_PROPOSED", "HOLD"):
            alerts.append(dec)
    return alerts
