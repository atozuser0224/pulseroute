"""Per-chat-room archive folders, relationship inference, and local RAG.

Every incoming chat notification is mirrored into a folder per chat room under
the current user's data directory::

    <user_data_dir>/chat_rooms/<safe-room-folder>/
        messages.jsonl      # append-only notification history
        meta.json           # room title, timestamps, participants, counts
        relationship.json   # inferred or manually corrected relationship

Retrieval is dependency-free: messages are read from the room folder and ranked
with a small BM25 + Korean character n-gram scorer, so the agent can reference
past conversations without an external vector database.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import threading
import unicodedata
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from backend import db

ROOMS_DIRNAME = "chat_rooms"
MESSAGES_FILENAME = "messages.jsonl"
META_FILENAME = "meta.json"
RELATIONSHIP_FILENAME = "relationship.json"

_LOCK = threading.RLock()

RELATIONSHIP_LABELS: dict[str, str] = {
    "family": "가족",
    "partner": "연인·배우자",
    "friend": "친구",
    "coworker": "직장·동료",
    "school": "학교·동아리",
    "group": "모임·단체",
    "service": "서비스·공지",
    "unknown": "미분류",
}
RELATIONSHIP_TYPES = tuple(RELATIONSHIP_LABELS)
TONE_TYPES = ("casual", "polite", "neutral")

_SERVICE_KEYWORDS = (
    "토스",
    "toss",
    "배달의민족",
    "배민",
    "쿠팡",
    "택배",
    "운송장",
    "배송",
    "주문",
    "배달",
    "은행",
    "신한",
    "국민은행",
    "카카오뱅크",
    "토스뱅크",
    "우리은행",
    "하나은행",
    "농협",
    "카드",
    "청구",
    "결제",
    "승인",
    "입금",
    "출금",
    "송금",
    "정산",
    "인증번호",
    "otp",
    "고객센터",
    "쿠폰",
    "포인트",
    "구독",
    "멤버십",
    "캠페인",
    "공지",
    "광고",
)
_FAMILY_STRONG = (
    "엄마",
    "아빠",
    "어머니",
    "아버지",
    "부모님",
    "할머니",
    "할아버지",
    "외할머니",
    "외할아버지",
    "친할머니",
    "친할아버지",
    "이모",
    "삼촌",
    "고모",
    "가족",
    "우리집",
    "집사람",
    "아들",
    "딸",
    "조카",
    "사촌",
    "처형",
    "장모",
    "장인",
    "시어머니",
    "시아버지",
)
_SIBLING_SHORT_RE = re.compile(
    r"^(?:우리\s*)?(?:큰|작은|막내|첫째|둘째|셋째)?\s*"
    r"(?:형|누나|언니|오빠|동생)(?:님|야|아)?$"
)
_SIBLING_SUFFIX_RE = re.compile(r"(?:형|누나|언니|오빠|동생)$")
_PARTNER_KEYWORDS = (
    "여친",
    "남친",
    "여자친구",
    "남자친구",
    "와이프",
    "아내",
    "남편",
    "신랑",
    "신부",
    "여보",
    "자기야",
    "배우자",
    "연인",
)
_COWORKER_KEYWORDS = (
    "회사",
    "직장",
    "팀장",
    "팀원",
    "부장",
    "과장",
    "차장",
    "대리",
    "사원",
    "상사",
    "동료",
    "알바",
    "아르바이트",
    "사장님",
    "사장",
    "거래처",
    "고객",
    "인턴",
    "주임",
    "실장",
    "수석",
)
_SCHOOL_KEYWORDS = (
    "학교",
    "학과",
    "교수",
    "조교",
    "수업",
    "강의",
    "팀플",
    "과제",
    "동아리",
    "학회",
    "학생회",
    "선배",
    "후배",
    "동기",
    "동창",
    "반장",
    "수강",
    "전공",
    "대학교",
    "고등학교",
    "중학교",
    "풋살",
    "축구",
    "농구",
    "밴드",
    "방송부",
)
_FRIEND_KEYWORDS = (
    "친구",
    "절친",
    "베프",
    "동창",
    "지인",
    "친한",
    "단짝",
    "동기",
)
_GROUP_MARKERS = (
    "단톡",
    "단체",
    "그룹",
    "팀방",
    "모임방",
    "동아리",
    "학회",
    "학생회",
    "팀플",
    "조별",
    "반톡",
    "수강생",
    "멤버",
    "회원",
)
_GROUP_SUFFIX_RE = re.compile(r"(?:외\s*\d+명|,\s*\d+명|님\s*외\s*\d+|\(\d+\))$")
_GENERIC_ROOM_NAMES = {
    "카카오톡",
    "카톡",
    "단톡방",
    "대화방",
    "메시지",
    "알림",
    "unknown",
    "이름 없는 대화방",
}
_ROLE_SUFFIX_RE = re.compile(
    r"(?:님|씨|누나|오빠|형|언니|동생|쌤|선생님|교수님|교수|"
    r"팀장님|팀장|과장님|과장|부장님|부장|차장님|차장|"
    r"대리님|대리|사장님|사장|반장|선배님|선배|후배님|후배)$"
)
_UNSAFE_FOLDER_RE = re.compile(r"[^\w.-]+", re.UNICODE)
_WORD_RE = re.compile(r"[0-9a-z가-힣]+", re.UNICODE)
_RESERVED_WINDOWS_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *{f"com{i}" for i in range(1, 10)},
    *{f"lpt{i}" for i in range(1, 10)},
}
_BM25_K1 = 1.2
_BM25_B = 0.75


def _now_iso() -> str:
    return db.now_iso()


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def rooms_root(data_dir: Path | str | None = None) -> Path:
    base = Path(data_dir) if data_dir is not None else db.get_user_data_dir()
    return base / ROOMS_DIRNAME


def room_folder_name(room_title: str) -> str:
    """Return a deterministic, path-safe folder name with a short title hash."""
    raw = unicodedata.normalize("NFC", str(room_title or "").strip()) or "이름 없는 대화방"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    slug = _UNSAFE_FOLDER_RE.sub("_", raw).strip("._-") or "room"
    if len(slug) > 32:
        slug = slug[:32].rstrip("._-") or "room"
    if slug.lower() in _RESERVED_WINDOWS_NAMES:
        slug = f"room_{slug}"
    return f"{slug}__{digest}"


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        pass
    return default


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(path)


def _read_messages(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    messages: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        raw = line.strip()
        if not raw:
            continue
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict):
            messages.append(item)
    return messages


def _sorted_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    indexed = list(enumerate(messages))
    indexed.sort(
        key=lambda pair: (
            str(pair[1].get("timestamp") or pair[1].get("saved_at") or ""),
            pair[0],
        )
    )
    return [item for _, item in indexed]


def _normalize_notification(payload: dict[str, Any], room_title: str) -> dict[str, Any]:
    raw_id = str(payload.get("id") or "").strip()
    text = str(payload.get("text") or "")
    return {
        "id": raw_id or f"ntf_{uuid.uuid4().hex[:10]}",
        "package_name": str(payload.get("package_name") or "com.kakao.talk"),
        "room_title": room_title,
        "sender": str(payload.get("sender") or "").strip(),
        "text": text,
        "timestamp": str(payload.get("timestamp") or _now_iso()),
        "saved_at": _now_iso(),
    }


def _build_meta(
    room_title: str,
    folder: str,
    messages: list[dict[str, Any]],
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    previous = previous or {}
    timestamps = [
        str(m.get("timestamp") or m.get("saved_at") or "")
        for m in messages
        if str(m.get("timestamp") or m.get("saved_at") or "")
    ]
    participants = sorted(
        {
            str(m.get("sender") or "").strip()
            for m in messages
            if str(m.get("sender") or "").strip()
        }
    )
    package_name = ""
    for item in reversed(messages):
        pkg = str(item.get("package_name") or "").strip()
        if pkg:
            package_name = pkg
            break
    now = _now_iso()
    return {
        "room_title": room_title,
        "folder": folder,
        "package_name": package_name or str(previous.get("package_name") or ""),
        "created_at": str(previous.get("created_at") or now),
        "updated_at": now,
        "message_count": len(messages),
        "first_message_at": timestamps[0] if timestamps else "",
        "last_message_at": max(timestamps) if timestamps else "",
        "participants": participants[:20],
    }


def _assistance_for(
    relation_type: str,
    *,
    is_group: bool,
    confidence: float,
) -> dict[str, Any]:
    if relation_type == "family":
        style, intervene = "friendly", "normal"
        guidance = "가족 대화로 추정돼요. 편하게 안부와 일정을 챙기되, 다른 가족 일정과 충돌을 먼저 확인하세요."
    elif relation_type == "partner":
        style, intervene = "friendly", "normal"
        guidance = "연인·배우자와의 대화로 추정돼요. 개인 시간과 약속을 우선 챙기고 부드럽게 확인하세요."
    elif relation_type == "friend":
        if confidence < 0.5:
            style, intervene = "cautious", "cautious"
            guidance = "1:1 대화지만 관계 단서가 약해요. 반말로 단정하지 말고 중립적으로 확인하세요."
        else:
            style, intervene = "friendly", "normal"
            guidance = "친구와의 대화로 추정돼요. 친근하게 약속 시간·장소를 확인하고 잡담에는 과하게 개입하지 마세요."
    elif relation_type == "coworker":
        style, intervene = "polite", "cautious"
        guidance = "직장·업무 관계로 추정돼요. 존댓말과 업무 시간을 존중하고, 확인 없는 일정 변경은 피하세요."
    elif relation_type == "school":
        style, intervene = "polite", "normal"
        guidance = "학교·동아리 관계로 추정돼요. 수업·모임 시간과 겹치지 않는지 확인하고 예의를 지키세요."
    elif relation_type == "group":
        style, intervene = "cautious", "cautious"
        guidance = "단체 대화방이에요. 제3자 잡담에는 개입하지 말고, 명확한 공지·약속에만 반응하세요."
    elif relation_type == "service":
        style, intervene = "informational", "info_only"
        guidance = "서비스·공지 알림이에요. 인사·약속 조율보다 정보 요약과 필요한 일정 반영만 처리하세요."
    else:
        style, intervene = "cautious", "cautious"
        guidance = "관계 단서가 부족해요. 추측하지 말고 중립적으로 확인하세요."
    if is_group and relation_type not in {"service", "group"}:
        style = "cautious"
        intervene = "cautious"
        guidance += " 단체방이므로 제3자 대화에는 조용히 있는 것이 좋아요."
    return {
        "style": style,
        "intervene": intervene,
        "guidance": guidance,
    }


def extract_name_stems(names: list[str]) -> list[str]:
    """Return raw names plus honorific-stripped stems for person matching."""
    cleaned = [str(name or "").strip() for name in names if str(name or "").strip()]
    return sorted(_name_stems("", cleaned))


def _name_stems(room_title: str, senders: list[str]) -> set[str]:
    stems: set[str] = set()
    for raw in [room_title, *senders]:
        text = str(raw or "").strip()
        if not text:
            continue
        stems.add(text)
        current = text
        for _ in range(3):
            stripped = _ROLE_SUFFIX_RE.sub("", current).strip()
            if stripped == current:
                break
            current = stripped
            if len(current) >= 2:
                stems.add(current)
    return {item for item in stems if len(item) >= 2 and item not in _GENERIC_ROOM_NAMES}


def _group_detected(room_title: str, messages: list[dict[str, Any]]) -> bool:
    title = str(room_title or "").strip()
    if any(marker in title for marker in _GROUP_MARKERS) or _GROUP_SUFFIX_RE.search(title):
        return True
    senders = {
        str(item.get("sender") or "").strip()
        for item in messages
        if str(item.get("sender") or "").strip()
    }
    return len(senders) > 1


def _matching_memories(
    memories: list[dict[str, Any]] | None,
    stems: set[str],
) -> list[tuple[str, str, str]]:
    """Return (relationship_type, keyword, fact) evidence from user memories."""
    hits: list[tuple[str, str, str]] = []
    if not memories:
        return hits
    keyword_groups = (
        ("family", _FAMILY_STRONG + ("형", "누나", "언니", "오빠", "동생")),
        ("partner", _PARTNER_KEYWORDS),
        ("coworker", _COWORKER_KEYWORDS),
        # "고등학교 친구" / "동아리 친구" -> friend is the closer relationship.
        ("friend", _FRIEND_KEYWORDS),
        ("school", _SCHOOL_KEYWORDS),
    )
    for item in memories:
        fact = (
            str(item.get("fact") or "")
            if isinstance(item, dict)
            else str(item or "")
        ).strip()
        if not fact or not any(stem in fact for stem in stems):
            continue
        # Remove the person's own name first so "인서누나" does not trigger
        # the family keyword "누나" when the fact is about a friend.
        clean_fact = fact
        for stem in sorted((s for s in stems if s), key=len, reverse=True):
            clean_fact = clean_fact.replace(stem, " ")
        if not clean_fact.strip():
            clean_fact = fact
        for rel_type, keywords in keyword_groups:
            matched = next((kw for kw in keywords if kw in clean_fact), "")
            if matched:
                hits.append((rel_type, matched, fact))
                break
    return hits


def infer_relationship(
    room_title: str,
    messages: list[dict[str, Any]] | None = None,
    *,
    memories: list[dict[str, Any]] | None = None,
    package_name: str = "",
) -> dict[str, Any]:
    """Infer the relationship between the user and a chat room from local cues.

    The inference is deterministic and explainable: every result carries the
    reasons that produced it. Users can override it with ``set_relationship``.
    """
    room_title = str(room_title or "").strip() or "이름 없는 대화방"
    if memories is None:
        try:
            memories = db.get_user_memories(limit=200)
        except Exception:
            memories = []
    items = list(messages or [])
    senders = sorted(
        {
            str(item.get("sender") or "").strip()
            for item in items
            if str(item.get("sender") or "").strip()
        }
    )
    is_group = _group_detected(room_title, items)
    if not package_name:
        for item in reversed(items):
            pkg = str(item.get("package_name") or "").strip()
            if pkg:
                package_name = pkg
                break
    title_name_blob = " ".join([room_title, *senders]).lower()
    title_blob = room_title.lower()
    scores: dict[str, float] = {name: 0.0 for name in RELATIONSHIP_TYPES}
    reasons: dict[str, list[str]] = {name: [] for name in RELATIONSHIP_TYPES}

    def note(rel_type: str, score: float, reason: str) -> None:
        if score > scores.get(rel_type, 0.0):
            scores[rel_type] = score
        if reason not in reasons[rel_type]:
            reasons[rel_type].append(reason)

    # Service/bank/delivery notifications are treated as informational feeds.
    service_blob = f"{room_title} {package_name}".lower()
    service_hit = next((kw for kw in _SERVICE_KEYWORDS if kw in service_blob), "")
    if service_hit:
        note("service", 0.95, f"서비스 단서: '{service_hit}'")

    partner_hit = next((kw for kw in _PARTNER_KEYWORDS if kw in title_name_blob), "")
    if partner_hit:
        note("partner", 0.92, f"호칭·방 이름 단서: '{partner_hit}'")

    family_hit = next((kw for kw in _FAMILY_STRONG if kw in title_name_blob), "")
    if family_hit:
        note("family", 0.9, f"가족 호칭·방 이름 단서: '{family_hit}'")
    elif _SIBLING_SHORT_RE.match(room_title.lower()):
        note("family", 0.72, "가족을 부르는 호칭으로 보임")

    coworker_hit = next((kw for kw in _COWORKER_KEYWORDS if kw in title_name_blob), "")
    if coworker_hit:
        note("coworker", 0.85, f"직장·업무 단서: '{coworker_hit}'")

    school_hit = next((kw for kw in _SCHOOL_KEYWORDS if kw in title_name_blob), "")
    if school_hit:
        note("school", 0.85, f"학교·동아리 단서: '{school_hit}'")

    friend_hit = next((kw for kw in _FRIEND_KEYWORDS if kw in title_name_blob), "")
    if friend_hit:
        note("friend", 0.85, f"친구 단서: '{friend_hit}'")
    if _SIBLING_SUFFIX_RE.search(room_title) and not family_hit:
        note("friend", 0.55, "친근한 호칭(누나·오빠·형·언니·동생)으로 보임")

    stems = _name_stems(room_title, senders)
    for rel_type, keyword, fact in _matching_memories(memories, stems):
        snippet = fact[:60]
        note(rel_type, 0.9, f"장기 기억: '{keyword}' ({snippet})")

    if is_group:
        note("group", 0.6, "여러 명이 참여하는 단체 대화")
        if not any(marker in title_blob for marker in _GROUP_MARKERS):
            note("group", 0.6, "발신자가 여러 명인 대화방")

    if not is_group and max(scores.values(), default=0.0) < 0.5:
        # A named 1:1 room without explicit cues is most likely a personal contact.
        note("friend", 0.45, "1:1 대화, 뚜렷한 관계 단서 없음(추정)")

    best_type = "unknown"
    best_score = 0.0
    for rel_type in (
        "service",
        "partner",
        "family",
        "coworker",
        "school",
        "friend",
        "group",
        "unknown",
    ):
        score = scores.get(rel_type, 0.0)
        if score > best_score:
            best_type = rel_type
            best_score = score
    if best_score <= 0:
        best_type = "unknown"
        best_score = 0.3
        reasons["unknown"] = ["관계 단서가 부족함"]

    model_relation: dict[str, Any] | None = None
    try:
        from backend.agent import judgments

        model_relation = judgments.judge_relationship(
            room_title,
            package_name=package_name,
            messages=items,
            memories=memories,
        )
    except Exception:
        model_relation = None
    model_metadata: dict[str, Any] = {}
    if isinstance(model_relation, dict):
        model_type = str(model_relation.get("type") or "unknown")
        model_prob = _as_float(model_relation.get("type_probability"))
        if model_type in RELATIONSHIP_LABELS and model_prob >= 0.55:
            best_type = model_type
            best_score = max(0.3, min(0.98, model_prob))
            model_reason = (
                f"판단 모델({model_relation.get('model') or 'decider-4b'}): "
                f"{RELATIONSHIP_LABELS.get(model_type, RELATIONSHIP_LABELS['unknown'])} "
                f"확률 {model_prob:.2f}"
            )
            existing = reasons.setdefault(model_type, [])
            if model_reason not in existing:
                existing.insert(0, model_reason)
        model_group = _as_float(model_relation.get("is_group"))
        if model_group >= 0.7:
            is_group = True
        elif (
            model_group <= 0.3
            and is_group
            and len(senders) <= 1
            and not any(marker in title_blob for marker in _GROUP_MARKERS)
            and not _GROUP_SUFFIX_RE.search(room_title)
        ):
            is_group = False
        model_metadata = {
            "model": str(model_relation.get("model") or ""),
            "type_probability": round(model_prob, 4),
            "closeness": model_relation.get("closeness"),
            "intervention": str(model_relation.get("intervention") or ""),
            "intervention_probability": round(
                _as_float(model_relation.get("intervention_probability")), 4
            ),
        }

    confidence = round(min(0.98, best_score), 2)
    if best_type in {"family", "partner", "friend"}:
        tone = "casual" if confidence >= 0.5 else "neutral"
    elif best_type in {"coworker", "school"}:
        tone = "polite"
    else:
        tone = "neutral"
    assistance = _assistance_for(best_type, is_group=is_group, confidence=confidence)
    if model_metadata:
        model_intervention = model_metadata.get("intervention")
        intervention_confidence = _as_float(
            model_metadata.get("intervention_probability")
        )
        if intervention_confidence >= 0.65 and model_intervention == "INFO_ONLY":
            assistance["style"] = "informational"
            assistance["intervene"] = "info_only"
        elif intervention_confidence >= 0.65 and model_intervention == "CAUTIOUS":
            assistance["style"] = "cautious"
            assistance["intervene"] = "cautious"
    result = {
        "room_title": room_title,
        "type": best_type,
        "label": RELATIONSHIP_LABELS.get(best_type, RELATIONSHIP_LABELS["unknown"]),
        "confidence": confidence,
        "is_group": bool(is_group),
        "tone": tone,
        "reasons": (reasons.get(best_type) or ["관계 단서가 부족함"])[:4],
        "participants": senders[:20],
        "assistance": assistance,
        "source": "inferred",
        "updated_at": _now_iso(),
    }
    if model_metadata:
        result["decision_model"] = model_metadata
    return result


def _archive_messages(
    room_title: str,
    notifications: list[dict[str, Any]],
    *,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    clean_title = str(room_title or "").strip() or "이름 없는 대화방"
    folder = room_folder_name(clean_title)
    root = rooms_root(data_dir)
    room_dir = root / folder
    with _LOCK:
        room_dir.mkdir(parents=True, exist_ok=True)
        messages_path = room_dir / MESSAGES_FILENAME
        meta_path = room_dir / META_FILENAME
        relationship_path = room_dir / RELATIONSHIP_FILENAME

        existing = _read_messages(messages_path)
        existing_ids = {
            str(item.get("id"))
            for item in existing
            if str(item.get("id") or "").strip()
        }
        added: list[dict[str, Any]] = []
        for payload in notifications:
            normalized = _normalize_notification(payload, clean_title)
            if normalized["id"] in existing_ids:
                continue
            existing_ids.add(normalized["id"])
            added.append(normalized)

        if added:
            with messages_path.open("a", encoding="utf-8") as fh:
                for item in added:
                    fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        all_messages = existing + added

        previous_meta = _read_json(meta_path, {})
        if added or not isinstance(previous_meta, dict) or not previous_meta:
            meta = _build_meta(clean_title, folder, all_messages, previous_meta if isinstance(previous_meta, dict) else None)
            _write_json_atomic(meta_path, meta)
        else:
            meta = previous_meta

        existing_rel = _read_json(relationship_path, {})
        if isinstance(existing_rel, dict) and existing_rel.get("source") == "manual":
            relationship = existing_rel
        elif added or not isinstance(existing_rel, dict) or not existing_rel:
            package_name = str(meta.get("package_name") or "")
            relationship = infer_relationship(
                clean_title,
                all_messages,
                memories=[] if data_dir is not None else None,
                package_name=package_name,
            )
            relationship["folder"] = folder
            _write_json_atomic(relationship_path, relationship)
        else:
            relationship = existing_rel
            relationship.setdefault("folder", folder)
    return {
        "room_title": clean_title,
        "folder": folder,
        "folder_path": str(room_dir),
        "meta": meta,
        "relationship": relationship,
    }


def archive_notification(
    notification: dict[str, Any],
    *,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Mirror one notification into its chat-room folder (idempotent by id)."""
    room_title = str(notification.get("room_title") or "").strip()
    return _archive_messages(room_title, [notification], data_dir=data_dir)


def sync_room_from_db(
    room_title: str,
    *,
    data_dir: Path | str | None = None,
    db_path: Path | None = None,
    limit: int = 5000,
) -> dict[str, Any] | None:
    """Backfill missing notifications for one room from SQLite into its folder."""
    clean_title = str(room_title or "").strip()
    if not clean_title:
        return None
    rows = db.get_notifications(limit=limit, room_title=clean_title, db_path=db_path)
    if not rows:
        return None
    ordered = _sorted_messages(list(reversed(rows)))
    return _archive_messages(clean_title, ordered, data_dir=data_dir)


def sync_all_from_db(
    *,
    data_dir: Path | str | None = None,
    db_path: Path | None = None,
    limit: int = 5000,
) -> int:
    """Backfill all notifications currently in SQLite into per-room folders."""
    rows = db.get_notifications(limit=limit, db_path=db_path)
    if not rows:
        return 0
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in reversed(rows):
        title = str(row.get("room_title") or "").strip() or "이름 없는 대화방"
        grouped.setdefault(title, []).append(row)
    for title, items in grouped.items():
        _archive_messages(title, _sorted_messages(items), data_dir=data_dir)
    return len(grouped)


def list_rooms(
    *,
    limit: int = 50,
    sync_from_db: bool = True,
    data_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """List archived chat rooms with relationship summaries, newest first."""
    if sync_from_db:
        try:
            sync_all_from_db(data_dir=data_dir)
        except Exception:
            pass
    root = rooms_root(data_dir)
    if not root.exists():
        return []
    rooms: list[dict[str, Any]] = []
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        meta = _read_json(entry / META_FILENAME, {})
        rel = _read_json(entry / RELATIONSHIP_FILENAME, {})
        if not isinstance(meta, dict) or not meta:
            continue
        if not isinstance(rel, dict) or not rel:
            messages = _read_messages(entry / MESSAGES_FILENAME)
            rel = infer_relationship(
                str(meta.get("room_title") or entry.name),
                messages,
                package_name=str(meta.get("package_name") or ""),
            )
        rel = {**rel, "folder": entry.name}
        rooms.append(
            {
                "room_title": str(meta.get("room_title") or ""),
                "folder": entry.name,
                "message_count": int(meta.get("message_count") or 0),
                "last_message_at": str(meta.get("last_message_at") or ""),
                "participants": list(meta.get("participants") or []),
                "relationship": rel,
            }
        )
    rooms.sort(
        key=lambda item: (item.get("last_message_at", ""), item.get("folder", "")),
        reverse=True,
    )
    return rooms[: max(1, int(limit))]


def get_room(
    room_title: str,
    *,
    limit: int = 100,
    sync_from_db: bool = True,
    data_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """Return a room's metadata, relationship, and recent messages (oldest first)."""
    clean_title = str(room_title or "").strip()
    if not clean_title:
        return None
    if sync_from_db:
        try:
            sync_room_from_db(clean_title, data_dir=data_dir)
        except Exception:
            pass
    folder = room_folder_name(clean_title)
    room_dir = rooms_root(data_dir) / folder
    meta = _read_json(room_dir / META_FILENAME, {})
    if not isinstance(meta, dict) or not meta:
        return None
    messages = _sorted_messages(_read_messages(room_dir / MESSAGES_FILENAME))
    if limit > 0:
        messages = messages[-int(limit) :]
    relationship = _read_json(room_dir / RELATIONSHIP_FILENAME, {})
    if not isinstance(relationship, dict) or not relationship:
        relationship = infer_relationship(
            clean_title,
            messages,
            package_name=str(meta.get("package_name") or ""),
        )
    relationship = {**relationship, "folder": folder}
    return {
        "room_title": clean_title,
        "folder": folder,
        "meta": meta,
        "relationship": relationship,
        "messages": messages,
    }


def _tokenize(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFC", str(text or "").lower())
    tokens: list[str] = []
    for word in _WORD_RE.findall(normalized):
        tokens.append(word)
        if len(word) >= 2:
            for idx in range(len(word) - 1):
                tokens.append(word[idx : idx + 2])
            if len(word) >= 3:
                for idx in range(len(word) - 2):
                    tokens.append(word[idx : idx + 3])
    return tokens


def _search_messages(
    messages: list[dict[str, Any]],
    query: str,
    *,
    limit: int = 5,
    exclude_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    excluded = exclude_ids or set()
    pool = [
        item
        for item in messages
        if str(item.get("id") or "") not in excluded
    ]
    if not pool:
        return []
    query_norm = unicodedata.normalize("NFC", str(query or "").strip().lower())
    limit = max(1, int(limit))
    if not query_norm:
        latest = list(reversed(pool))[:limit]
        return [_hit(item, 0.0) for item in latest]

    query_tokens = list(dict.fromkeys(_tokenize(query_norm)))
    if not query_tokens:
        return []

    docs: list[tuple[dict[str, Any], Counter[str], int, str]] = []
    df: Counter[str] = Counter()
    total_len = 0
    for item in pool:
        raw_text = str(item.get("text") or "")
        normalized_text = unicodedata.normalize("NFC", raw_text.lower())
        tokens = _tokenize(raw_text)
        tf = Counter(tokens)
        docs.append((item, tf, len(tokens), normalized_text))
        total_len += len(tokens)
        for token in set(tokens):
            df[token] += 1
    doc_count = len(docs)
    avgdl = total_len / doc_count if doc_count else 1.0
    hits: list[dict[str, Any]] = []
    for item, tf, doc_len, normalized_text in docs:
        score = 0.0
        for term in query_tokens:
            freq = tf.get(term, 0)
            if not freq:
                continue
            idf = math.log(
                1.0 + (doc_count - df[term] + 0.5) / (df[term] + 0.5)
            )
            denom = freq + _BM25_K1 * (
                1.0 - _BM25_B + _BM25_B * doc_len / (avgdl or 1.0)
            )
            score += idf * (freq * (_BM25_K1 + 1.0)) / denom
        if len(query_norm) >= 2 and query_norm in normalized_text:
            score += 2.5
        if score > 0:
            hits.append(_hit(item, round(score, 4)))
    hits.sort(
        key=lambda item: (item["score"], item.get("timestamp") or ""),
        reverse=True,
    )
    return hits[:limit]


def _hit(item: dict[str, Any], score: float) -> dict[str, Any]:
    return {
        "id": str(item.get("id") or ""),
        "room_title": str(item.get("room_title") or ""),
        "sender": str(item.get("sender") or ""),
        "text": str(item.get("text") or ""),
        "timestamp": str(item.get("timestamp") or item.get("saved_at") or ""),
        "package_name": str(item.get("package_name") or ""),
        "score": score,
    }


def search_room_memory(
    room_title: str,
    query: str = "",
    *,
    limit: int = 5,
    sync_from_db: bool = True,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Search a room folder with local RAG and return hits plus relationship."""
    clean_title = str(room_title or "").strip()
    folder = room_folder_name(clean_title) if clean_title else ""
    if sync_from_db and clean_title:
        try:
            sync_room_from_db(clean_title, data_dir=data_dir)
        except Exception:
            pass
    room_dir = rooms_root(data_dir) / folder if folder else None
    messages = (
        _sorted_messages(_read_messages(room_dir / MESSAGES_FILENAME))
        if room_dir is not None
        else []
    )
    relationship: dict[str, Any]
    if room_dir is not None:
        loaded = _read_json(room_dir / RELATIONSHIP_FILENAME, {})
        relationship = loaded if isinstance(loaded, dict) and loaded else infer_relationship(clean_title, messages)
    else:
        relationship = infer_relationship(clean_title, messages)
    if folder:
        relationship = {**relationship, "folder": folder}
    hits = _search_messages(messages, query, limit=limit)
    return {
        "room_title": clean_title,
        "folder": folder,
        "exists": bool(room_dir is not None and room_dir.exists()),
        "relationship": relationship,
        "query": query,
        "count": len(hits),
        "hits": hits,
    }


def _format_context_lines(
    relationship: dict[str, Any],
    room_title: str,
    folder: str,
    recent: list[dict[str, Any]],
    retrieved: list[dict[str, Any]],
    message_count: int,
) -> str:
    label = relationship.get("label") or RELATIONSHIP_LABELS.get(
        str(relationship.get("type") or "unknown"), "미분류"
    )
    relation_type = relationship.get("type") or "unknown"
    group_label = "단체" if relationship.get("is_group") else "1:1"
    confidence = _as_float(relationship.get("confidence"), 0.0)
    reasons = relationship.get("reasons") or []
    guidance = str(
        (relationship.get("assistance") or {}).get("guidance")
        or "관계 단서가 부족해요. 추측하지 말고 중립적으로 확인하세요."
    )
    lines = [
        f"[대화방 기억 · {room_title}]",
        f"- 폴더: {folder or '-'} (메시지 {message_count}개)",
        (
            f"- 관계: {label}({relation_type}) · {group_label} · "
            f"말투 {relationship.get('tone') or 'neutral'} · 신뢰도 {confidence:.2f}"
        ),
        f"- 관계 근거: {', '.join(str(r) for r in reasons[:3]) or '없음'}",
        f"- 도움 지침: {guidance}",
    ]
    recent_ids = {str(item.get("id") or "") for item in recent}
    older_hits = [
        item for item in retrieved if str(item.get("id") or "") not in recent_ids
    ]
    if older_hits:
        lines.append("- 관련 과거 대화(RAG):")
        for item in older_hits:
            lines.append(
                f"  · {item.get('timestamp', '')} {item.get('sender', '')}: "
                f"{str(item.get('text', ''))[:180]}"
            )
    if recent:
        lines.append("- 최근 대화:")
        for item in recent:
            lines.append(
                f"  · {item.get('timestamp', '')} {item.get('sender', '')}: "
                f"{str(item.get('text', ''))[:180]}"
            )
    elif not older_hits:
        lines.append("- 저장된 대화가 아직 없습니다.")
    return "\n".join(lines)


def build_room_context(
    room_title: str,
    query: str = "",
    *,
    recent_limit: int = 4,
    rag_limit: int = 4,
    sync_from_db: bool = True,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Assemble relationship + recent/RAG messages for prompts and tools."""
    clean_title = str(room_title or "").strip() or "이름 없는 대화방"
    if sync_from_db:
        try:
            sync_room_from_db(clean_title, data_dir=data_dir)
        except Exception:
            pass
    folder = room_folder_name(clean_title)
    room_dir = rooms_root(data_dir) / folder
    messages = _sorted_messages(_read_messages(room_dir / MESSAGES_FILENAME))
    meta = _read_json(room_dir / META_FILENAME, {})
    if not isinstance(meta, dict):
        meta = {}
    loaded_rel = _read_json(room_dir / RELATIONSHIP_FILENAME, {})
    if isinstance(loaded_rel, dict) and loaded_rel:
        relationship = loaded_rel
    else:
        relationship = infer_relationship(
            clean_title,
            messages,
            package_name=str(meta.get("package_name") or ""),
        )
    relationship = {**relationship, "folder": folder}
    recent = messages[-max(0, int(recent_limit)) :] if recent_limit > 0 else []
    retrieved = _search_messages(messages, query, limit=max(1, int(rag_limit)))
    context = _format_context_lines(
        relationship,
        clean_title,
        folder,
        recent,
        retrieved,
        int(meta.get("message_count") or len(messages)),
    )
    return {
        "room_title": clean_title,
        "folder": folder,
        "relationship": relationship,
        "recent": recent,
        "retrieved": retrieved,
        "context": context,
    }


def relationship_brief(
    room_titles: list[str],
    *,
    data_dir: Path | str | None = None,
) -> str:
    """Compact relationship summary for chat context snapshots."""
    unique_titles: list[str] = []
    for title in room_titles:
        clean = str(title or "").strip()
        if clean and clean not in unique_titles:
            unique_titles.append(clean)
    if not unique_titles:
        return "없음"
    try:
        memories = db.get_user_memories(limit=200)
    except Exception:
        memories = []
    parts: list[str] = []
    for title in unique_titles[:4]:
        folder = room_folder_name(title)
        room_dir = rooms_root(data_dir) / folder
        rel = _read_json(room_dir / RELATIONSHIP_FILENAME, {})
        if not isinstance(rel, dict) or not rel:
            messages = _sorted_messages(_read_messages(room_dir / MESSAGES_FILENAME))
            rel = infer_relationship(title, messages, memories=memories)
        label = str(rel.get("label") or RELATIONSHIP_LABELS.get(str(rel.get("type") or ""), "미분류"))
        group = "·단체" if rel.get("is_group") else ""
        parts.append(f"{title}={label}{group}")
    return ", ".join(parts)


def set_relationship(
    room_title: str,
    *,
    relationship_type: str | None = None,
    tone: str | None = None,
    label: str | None = None,
    data_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """Manually override a room's relationship; keeps the override on new messages."""
    clean_title = str(room_title or "").strip()
    if not clean_title:
        return None
    folder = room_folder_name(clean_title)
    room_dir = rooms_root(data_dir) / folder
    if not room_dir.exists():
        return None
    if relationship_type is not None:
        rel_type = str(relationship_type).strip()
        if rel_type not in RELATIONSHIP_LABELS:
            raise ValueError(
                f"지원하지 않는 관계 유형입니다: {rel_type} "
                f"(가능: {', '.join(RELATIONSHIP_TYPES)})"
            )
    else:
        rel_type = None
    if tone is not None:
        tone_value = str(tone).strip()
        if tone_value not in TONE_TYPES:
            raise ValueError(
                f"지원하지 않는 말투입니다: {tone_value} "
                f"(가능: {', '.join(TONE_TYPES)})"
            )
    else:
        tone_value = None
    meta = _read_json(room_dir / META_FILENAME, {})
    messages = _sorted_messages(_read_messages(room_dir / MESSAGES_FILENAME))
    current = _read_json(room_dir / RELATIONSHIP_FILENAME, {})
    if not isinstance(current, dict) or not current:
        current = infer_relationship(clean_title, messages)
    final_type = rel_type or str(current.get("type") or "unknown")
    if rel_type or label or tone_value is not None:
        if label:
            final_label = label.strip()
        elif rel_type and rel_type != str(current.get("type") or ""):
            final_label = RELATIONSHIP_LABELS[final_type]
        else:
            final_label = str(
                current.get("label") or RELATIONSHIP_LABELS[final_type]
            ).strip()
        updated = {
            **current,
            "room_title": clean_title,
            "folder": folder,
            "type": final_type,
            "label": final_label,
            "tone": tone_value or str(current.get("tone") or "neutral"),
            "confidence": 1.0 if rel_type else _as_float(current.get("confidence"), 0.5),
            "is_group": bool(current.get("is_group")),
            "reasons": ["사용자가 직접 지정"],
            "source": "manual",
            "updated_at": _now_iso(),
        }
        updated["assistance"] = _assistance_for(
            final_type,
            is_group=bool(updated.get("is_group")),
            confidence=_as_float(updated.get("confidence"), 1.0),
        )
        _write_json_atomic(room_dir / RELATIONSHIP_FILENAME, updated)
        return updated
    return current


def clear_rooms(data_dir: Path | str | None = None) -> None:
    """Remove the current data directory's chat room folders (used by reset)."""
    root = rooms_root(data_dir)
    with _LOCK:
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)
