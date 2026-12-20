"""Consolidated personal relationship graph built from per-room chat folders.

Rooms are great for retrieval, but people span rooms: ``인서누나`` may be a 1:1
room, ``인서`` may speak in a group room, and a memory fact may say they are a
church friend. This module merges those signals into one contact entry with
aliases and relationship guidance, and resolves fuzzy Korean mentions such as
``인서``, ``누나``, ``인서누아``, or ``그 친구``.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any

from backend import db, room_memory

PEOPLE_DIRNAME = "people"
GRAPH_FILENAME = "contacts.json"
GRAPH_VERSION = 1

_LOCK = threading.RLock()
_NORMALIZE_RE = re.compile(r"[^0-9a-z가-힣]+", re.UNICODE)

# Normalized relationship words users may say without a name.
_RELATION_QUERY_HINTS: dict[str, tuple[str, ...]] = {
    "여자친구": ("partner",),
    "남자친구": ("partner",),
    "여친": ("partner",),
    "남친": ("partner",),
    "와이프": ("partner",),
    "남편": ("partner",),
    "아내": ("partner",),
    "신랑": ("partner",),
    "연인": ("partner",),
    "가족": ("family",),
    "엄마": ("family",),
    "아빠": ("family",),
    "누나": ("family", "friend"),
    "오빠": ("family", "friend"),
    "언니": ("family", "friend"),
    "형": ("family", "friend"),
    "동생": ("family", "friend"),
    "팀장": ("coworker",),
    "상사": ("coworker",),
    "동료": ("coworker",),
    "회사": ("coworker",),
    "직장": ("coworker",),
    "동아리": ("school",),
    "학교": ("school",),
    "선배": ("school",),
    "후배": ("school",),
    "절친": ("friend",),
    "베프": ("friend",),
    "친구": ("friend",),
}


def people_dir(data_dir: Path | str | None = None) -> Path:
    base = Path(data_dir) if data_dir is not None else db.get_user_data_dir()
    return base / PEOPLE_DIRNAME


def graph_path(data_dir: Path | str | None = None) -> Path:
    return people_dir(data_dir) / GRAPH_FILENAME


def _now_iso() -> str:
    return db.now_iso()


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


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize(text: str) -> str:
    value = unicodedata.normalize("NFC", str(text or "").lower())
    return _NORMALIZE_RE.sub("", value)


def _variants(text: str) -> set[str]:
    variants = {_normalize(text)}
    for stem in room_memory.extract_name_stems([text]):
        variants.add(_normalize(stem))
    return {item for item in variants if item}


def _bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[idx : idx + 2] for idx in range(len(text) - 1)}


def _dice(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return (2.0 * len(left & right)) / (len(left) + len(right))


def _memory_signature(memories: list[dict[str, Any]]) -> str:
    parts = sorted(
        f"{item.get('id', '')}:{item.get('updated_at', '')}:{item.get('fact', '')}"
        for item in memories
        if isinstance(item, dict)
    )
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _load_user_memories(include_memories: bool) -> list[dict[str, Any]]:
    if not include_memories:
        return []
    try:
        return db.get_user_memories(limit=500)
    except Exception:
        return []


def _match_memories(
    memories: list[dict[str, Any]],
    alias_norms: set[str],
) -> list[dict[str, Any]]:
    if not memories:
        return []
    strong_aliases = {a for a in alias_norms if len(a) >= 2}
    if not strong_aliases:
        return []
    matched: list[dict[str, Any]] = []
    for item in memories:
        fact = str(item.get("fact") or "")
        norm_fact = _normalize(fact)
        if any(alias in norm_fact for alias in strong_aliases):
            matched.append(item)
    return matched


def _person_id(canonical_name: str) -> str:
    digest = hashlib.sha1(
        unicodedata.normalize("NFC", canonical_name.strip()).encode("utf-8")
    ).hexdigest()[:10]
    return f"person_{digest}"


def _unique_names(names: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in names:
        name = str(raw or "").strip()
        key = _normalize(name)
        if not name or not key or key in seen:
            continue
        seen.add(key)
        result.append(name)
    return result


def _build_clusters(
    room_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge names across rooms by honorific-stripped stems and 1:1 ownership."""
    entries: list[dict[str, Any]] = []
    for room_idx, record in enumerate(room_records):
        detail = record["detail"]
        meta = detail.get("meta") or {}
        title = str(detail.get("room_title") or "").strip()
        is_group = bool(record["is_group"])
        participants = [
            str(name or "").strip()
            for name in (meta.get("participants") or [])
            if str(name or "").strip()
        ]
        if not participants:
            participants = _unique_names(
                [str(msg.get("sender") or "") for msg in detail.get("messages") or []]
            )
        if is_group:
            names = _unique_names(participants)
        else:
            names = _unique_names([title, *participants])
        for name in names:
            entries.append(
                {
                    "name": name,
                    "room_idx": room_idx,
                    "stems": room_memory.extract_name_stems([name]) or [name],
                    "is_group": is_group,
                    "title": title,
                }
            )
    if not entries:
        return []

    parent = list(range(len(entries)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_l = find(left)
        root_r = find(right)
        if root_l != root_r:
            parent[root_r] = root_l

    stem_owner: dict[str, int] = {}
    room_entries: dict[int, list[int]] = {}
    for idx, entry in enumerate(entries):
        room_entries.setdefault(entry["room_idx"], []).append(idx)
        for stem in entry["stems"]:
            normalized_stem = _normalize(stem)
            if len(normalized_stem) < 2:
                continue
            if normalized_stem in stem_owner:
                union(idx, stem_owner[normalized_stem])
            else:
                stem_owner[normalized_stem] = idx

    # All names inside a 1:1 room refer to the same contact (e.g. room
    # "인서누나" with sender "인서").
    for room_idx, indices in room_entries.items():
        if len(indices) > 1 and not room_records[room_idx]["is_group"]:
            for idx in indices[1:]:
                union(indices[0], idx)

    grouped: dict[int, list[dict[str, Any]]] = {}
    for idx, entry in enumerate(entries):
        grouped.setdefault(find(idx), []).append(entry)
    clusters: list[dict[str, Any]] = []
    for root in grouped:
        clusters.append({"entries": grouped[root]})
    return clusters


def _prepare_room_records(
    rooms: list[dict[str, Any]],
    *,
    data_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for room in rooms:
        title = str(room.get("room_title") or "").strip()
        if not title:
            continue
        detail = room_memory.get_room(
            title,
            limit=0,
            sync_from_db=False,
            data_dir=data_dir,
        )
        if not detail:
            continue
        relationship = detail.get("relationship") or room.get("relationship") or {}
        meta = detail.get("meta") or {}
        records.append(
            {
                "room_title": title,
                "folder": str(detail.get("folder") or room.get("folder") or ""),
                "is_group": bool(relationship.get("is_group")),
                "detail": detail,
                "meta": meta,
                "relationship": relationship,
                "last_message_at": str(meta.get("last_message_at") or ""),
                "message_count": int(meta.get("message_count") or 0),
            }
        )
    return records


def _room_context(record: dict[str, Any], person_names: list[str]) -> dict[str, Any]:
    detail = record["detail"]
    relation = record["relationship"]
    messages = detail.get("messages") or []
    last_text = ""
    for item in reversed(messages):
        sender = str(item.get("sender") or "").strip()
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if not person_names or sender in person_names or any(
            part in sender for part in person_names
        ):
            last_text = text[:160]
            break
    if not last_text and messages:
        last_text = str(messages[-1].get("text") or "")[:160]
    return {
        "room_title": record["room_title"],
        "folder": record["folder"],
        "is_group": bool(record["is_group"]),
        "relationship_type": str(relation.get("type") or "unknown"),
        "relationship_label": str(
            relation.get("label")
            or room_memory.RELATIONSHIP_LABELS.get(str(relation.get("type") or ""), "미분류")
        ),
        "message_count": int(record["message_count"]),
        "last_message_at": record["last_message_at"],
        "last_message": last_text,
    }


def _display_name_for_cluster(
    names: list[str],
    room_indices: list[int],
    room_records: list[dict[str, Any]],
) -> str:
    # Prefer the user's own saved 1:1 room title.
    one_to_one = [
        room_records[idx]
        for idx in room_indices
        if not room_records[idx]["is_group"] and room_records[idx]["room_title"]
    ]
    if one_to_one:
        best = max(
            one_to_one,
            key=lambda rec: (rec["last_message_at"], rec["message_count"]),
        )
        return best["room_title"]
    # Otherwise use the most frequently seen sender name.
    counts: dict[str, int] = {name: 0 for name in names}
    normalized_names = {name: _normalize(name) for name in names}
    for idx in room_indices:
        for msg in room_records[idx]["detail"].get("messages") or []:
            sender = str(msg.get("sender") or "").strip()
            sender_norm = _normalize(sender)
            for name, norm in normalized_names.items():
                if sender == name or (sender_norm and norm and (norm in sender_norm or sender_norm in norm)):
                    counts[name] += 1
                    break
    if counts:
        return max(names, key=lambda name: (counts.get(name, 0), -len(name), name))
    return names[0]


def _pick_relationship(
    *,
    display_name: str,
    canonical_name: str,
    room_indices: list[int],
    room_records: list[dict[str, Any]],
    memory_matches: list[dict[str, Any]],
) -> dict[str, Any]:
    one_to_one_indices = [
        idx for idx in room_indices if not room_records[idx]["is_group"]
    ]
    group_indices = [idx for idx in room_indices if room_records[idx]["is_group"]]

    # Manual room override wins over every inferred signal.
    for idx in one_to_one_indices:
        relation = room_records[idx]["relationship"]
        if str(relation.get("source") or "") == "manual":
            copied = dict(relation)
            copied["is_group"] = False
            copied["source"] = "manual"
            return copied

    if one_to_one_indices:
        primary_idx = max(
            one_to_one_indices,
            key=lambda idx: (
                room_records[idx]["last_message_at"],
                room_records[idx]["message_count"],
            ),
        )
        record = room_records[primary_idx]
        relation = room_memory.infer_relationship(
            record["room_title"],
            record["detail"].get("messages") or [],
            memories=memory_matches,
            package_name=str(record["meta"].get("package_name") or ""),
        )
        relation["is_group"] = False
        return relation

    if memory_matches:
        memory_relation = room_memory.infer_relationship(
            display_name,
            [],
            memories=memory_matches,
        )
        if memory_relation.get("type") != "group" and _as_float(
            memory_relation.get("confidence"), 0.0
        ) >= 0.5:
            memory_relation["is_group"] = False
            return memory_relation

    if group_indices:
        best_idx = max(
            group_indices,
            key=lambda idx: (
                _as_float(room_records[idx]["relationship"].get("confidence"), 0.0),
                room_records[idx]["message_count"],
            ),
        )
        best_record = room_records[best_idx]
        group_relation = dict(best_record["relationship"])
        if str(group_relation.get("type") or "unknown") not in {"group", "unknown"}:
            group_relation["confidence"] = max(
                0.4,
                round(_as_float(group_relation.get("confidence"), 0.6) - 0.1, 2),
            )
            group_relation["is_group"] = False
            group_relation["source"] = "group_context"
            group_relation["reasons"] = [
                f"단체방 '{best_record['room_title']}'의 관계 단서",
                *list(group_relation.get("reasons") or []),
            ][:4]
            return group_relation

    fallback = room_memory.infer_relationship(
        display_name,
        [],
        memories=memory_matches,
    )
    fallback["is_group"] = False
    return fallback


def _sender_matches_person(
    sender: str,
    names: list[str],
    stems: list[str],
) -> bool:
    sender_norm = _normalize(sender)
    if not sender_norm:
        return False
    for candidate in [*names, *stems]:
        candidate_norm = _normalize(candidate)
        if not candidate_norm:
            continue
        if (
            sender_norm == candidate_norm
            or candidate_norm in sender_norm
            or sender_norm in candidate_norm
        ):
            return True
    return False


def _build_cluster_person(
    cluster: dict[str, Any],
    room_records: list[dict[str, Any]],
    memories: list[dict[str, Any]],
) -> dict[str, Any]:
    entries = cluster["entries"]
    names = _unique_names([entry["name"] for entry in entries])
    room_indices = sorted({entry["room_idx"] for entry in entries})
    stems: list[str] = []
    for entry in entries:
        for stem in entry["stems"]:
            if stem not in stems:
                stems.append(stem)
    aliases = _unique_names([*names, *stems])
    display_name = _display_name_for_cluster(names, room_indices, room_records)
    stem_candidates = [
        _normalize(stem) for stem in stems if len(_normalize(stem)) >= 2
    ]
    canonical_name = (
        min(stem_candidates, key=lambda item: (len(item), item))
        if stem_candidates
        else _normalize(display_name)
    )
    if canonical_name == _normalize(display_name) and display_name:
        canonical_display = display_name
    else:
        canonical_display = canonical_name or display_name
    alias_norms = {_normalize(alias) for alias in aliases if _normalize(alias)}
    memory_matches = _match_memories(memories, alias_norms)
    relationship = _pick_relationship(
        display_name=display_name,
        canonical_name=canonical_name,
        room_indices=room_indices,
        room_records=room_records,
        memory_matches=memory_matches,
    )
    relationship.setdefault("room_title", display_name)
    relationship["is_group"] = False
    rooms = [
        _room_context(room_records[idx], [display_name, *names])
        for idx in room_indices
    ]
    rooms.sort(
        key=lambda item: (
            not item["is_group"],
            item["last_message_at"],
            item["message_count"],
        ),
        reverse=True,
    )
    message_count = 0
    for idx in room_indices:
        record = room_records[idx]
        messages = record["detail"].get("messages") or []
        matched = 0
        for msg in messages:
            sender = str(msg.get("sender") or "").strip()
            if not sender or _sender_matches_person(sender, names, stems):
                matched += 1
        if matched == 0 and not record["is_group"]:
            matched = len(messages)
        message_count += matched
    last_interaction_at = max(
        (str(room.get("last_message_at") or "") for room in rooms),
        default="",
    )
    return {
        "id": _person_id(canonical_display or display_name),
        "display_name": display_name,
        "canonical_name": canonical_display or display_name,
        "aliases": aliases,
        "relationship": relationship,
        "rooms": rooms,
        "memory_facts": [
            str(item.get("fact") or "")
            for item in memory_matches[:5]
            if str(item.get("fact") or "").strip()
        ],
        "message_count": message_count,
        "last_interaction_at": last_interaction_at,
    }


def build_graph(
    *,
    data_dir: Path | str | None = None,
    sync_from_db: bool = True,
    include_memories: bool = True,
) -> dict[str, Any]:
    """Rebuild and persist the consolidated people graph from room folders."""
    rooms = room_memory.list_rooms(
        limit=5000,
        sync_from_db=sync_from_db,
        data_dir=data_dir,
    )
    room_records = _prepare_room_records(rooms, data_dir=data_dir)
    memories = _load_user_memories(include_memories)
    people: list[dict[str, Any]] = []
    for cluster in _build_clusters(room_records):
        people.append(_build_cluster_person(cluster, room_records, memories))
    people.sort(
        key=lambda person: (
            str(person.get("last_interaction_at") or ""),
            int(person.get("message_count") or 0),
            str(person.get("display_name") or ""),
        ),
        reverse=True,
    )
    alias_index: dict[str, str] = {}
    for person in people:
        for alias in person.get("aliases") or []:
            norm = _normalize(alias)
            if norm:
                alias_index.setdefault(norm, person["id"])
    graph = {
        "version": GRAPH_VERSION,
        "updated_at": _now_iso(),
        "people_count": len(people),
        "memory_signature": _memory_signature(memories) if include_memories else "",
        "people": people,
        "alias_index": alias_index,
    }
    with _LOCK:
        _write_json_atomic(graph_path(data_dir), graph)
    return graph


def _graph_stale(path: Path, data_dir: Path | str | None) -> bool:
    try:
        graph_mtime = path.stat().st_mtime_ns
    except OSError:
        return True
    root = room_memory.rooms_root(data_dir)
    if not root.exists():
        return False
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        for filename in (
            room_memory.MESSAGES_FILENAME,
            room_memory.META_FILENAME,
            room_memory.RELATIONSHIP_FILENAME,
        ):
            candidate = entry / filename
            try:
                if candidate.exists() and candidate.stat().st_mtime_ns > graph_mtime:
                    return True
            except OSError:
                continue
    return False


def load_graph(
    *,
    data_dir: Path | str | None = None,
    refresh: bool = False,
    sync_from_db: bool = True,
    include_memories: bool = True,
) -> dict[str, Any]:
    """Return the cached people graph, rebuilding when folders or memories changed."""
    path = graph_path(data_dir)
    if not refresh and path.exists() and not _graph_stale(path, data_dir):
        loaded = _read_json(path, None)
        if isinstance(loaded, dict) and isinstance(loaded.get("people"), list):
            if include_memories:
                memories = _load_user_memories(True)
                signature = _memory_signature(memories)
                if str(loaded.get("memory_signature") or "") == signature:
                    return loaded
            else:
                return loaded
    return build_graph(
        data_dir=data_dir,
        sync_from_db=sync_from_db,
        include_memories=include_memories,
    )


def is_service_person(person: dict[str, Any]) -> bool:
    """True for automated senders (banks, delivery, notices) rather than humans."""
    relationship = person.get("relationship") or {}
    return str(relationship.get("type") or "") == "service"


def human_people(people: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return only personal contacts, excluding service/notice senders."""
    return [person for person in (people or []) if not is_service_person(person)]


def list_people(
    *,
    data_dir: Path | str | None = None,
    refresh: bool = False,
    sync_from_db: bool = True,
    include_memories: bool = True,
) -> dict[str, Any]:
    return load_graph(
        data_dir=data_dir,
        refresh=refresh,
        sync_from_db=sync_from_db,
        include_memories=include_memories,
    )


def _person_aliases(person: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("display_name", "canonical_name"):
        value = str(person.get(key) or "").strip()
        if value:
            values.append(value)
    values.extend(str(alias) for alias in person.get("aliases") or [] if str(alias).strip())
    return _unique_names(values)


def _score_person(
    query_norm: str,
    query_variants: set[str],
    query_bigrams: set[str],
    person: dict[str, Any],
) -> tuple[float, str, str]:
    best_score = 0.0
    best_on = ""
    best_value = ""
    for alias in _person_aliases(person):
        alias_norm = _normalize(alias)
        if not alias_norm:
            continue
        if query_norm == alias_norm:
            return 1.0, "exact", alias
        alias_variants = _variants(alias)
        common = query_variants & alias_variants
        if common:
            score = 0.94
            if score > best_score:
                best_score, best_on, best_value = score, "stem", alias
        if len(query_norm) >= 2 and query_norm in alias_norm:
            score = 0.82
            if len(query_norm) >= 4:
                score = 0.86
            if score > best_score:
                best_score, best_on, best_value = score, "substring", alias
        if len(alias_norm) >= 2 and alias_norm in query_norm:
            if len(query_norm) <= len(alias_norm) + 2:
                # Short query that merely contains a shorter alias: likely a
                # typo/variant (e.g. "인서누아"), so let full-alias fuzzy scores
                # compete instead of declaring an early mention match.
                coverage = len(alias_norm) / max(len(query_norm), 1)
                score = 0.6 + 0.2 * coverage
            else:
                score = min(0.9, 0.7 + 0.04 * len(alias_norm))
            if score > best_score:
                best_score, best_on, best_value = score, "mentioned", alias
        dice = _dice(query_bigrams, _bigrams(alias_norm))
        if dice >= 0.45:
            score = 0.5 + 0.4 * dice
            if score > best_score:
                best_score, best_on, best_value = score, "fuzzy", alias
    return best_score, best_on, best_value


def resolve_person(
    query: str = "",
    *,
    limit: int = 5,
    data_dir: Path | str | None = None,
    refresh: bool = False,
    sync_from_db: bool = True,
    include_memories: bool = True,
) -> dict[str, Any]:
    """Resolve a vague Korean mention to a person in the consolidated graph."""
    graph = load_graph(
        data_dir=data_dir,
        refresh=refresh,
        sync_from_db=sync_from_db,
        include_memories=include_memories,
    )
    people: list[dict[str, Any]] = list(graph.get("people") or [])
    bounded = max(1, min(int(limit), 20))
    raw_query = str(query or "").strip()
    query_norm = _normalize(raw_query)
    if not query_norm:
        recent = people[:bounded]
        return {
            "query": raw_query,
            "resolved": None,
            "confidence": 0.0,
            "ambiguous": False,
            "candidates": [
                {
                    "score": 0.0,
                    "matched_on": "recent",
                    "matched_value": "",
                    "person": person,
                }
                for person in recent
            ],
            "people_count": len(people),
        }

    query_variants = _variants(raw_query)
    query_bigrams = _bigrams(query_norm)
    scored: list[dict[str, Any]] = []
    for person in people:
        score, matched_on, matched_value = _score_person(
            query_norm,
            query_variants,
            query_bigrams,
            person,
        )
        if score > 0:
            scored.append(
                {
                    "score": round(score, 3),
                    "matched_on": matched_on,
                    "matched_value": matched_value,
                    "person": person,
                }
            )

    if not scored:
        # No name matched: fall back to relationship words ("그 친구").
        hint_key = ""
        for candidate in sorted(
            _RELATION_QUERY_HINTS.keys(),
            key=lambda value: len(value),
            reverse=True,
        ):
            if candidate in query_norm:
                hint_key = candidate
                break
        if hint_key:
            wanted = set(_RELATION_QUERY_HINTS[hint_key])
            for person in people:
                rel_type = str((person.get("relationship") or {}).get("type") or "")
                if rel_type in wanted:
                    scored.append(
                        {
                            "score": 0.6,
                            "matched_on": "relationship",
                            "matched_value": hint_key,
                            "person": person,
                        }
                    )

    scored.sort(
        key=lambda item: (
            item["score"],
            str(item["person"].get("last_interaction_at") or ""),
            int(item["person"].get("message_count") or 0),
        ),
        reverse=True,
    )
    candidates = scored[:bounded]
    best_score = candidates[0]["score"] if candidates else 0.0
    ambiguous = (
        len(
            [
                item
                for item in candidates
                if item["score"] >= max(0.55, best_score - 0.05)
            ]
        )
        > 1
    )
    resolved = (
        candidates[0]["person"]
        if candidates and not ambiguous and best_score >= 0.55
        else None
    )
    return {
        "query": raw_query,
        "resolved": resolved,
        "confidence": best_score,
        "ambiguous": ambiguous,
        "candidates": candidates,
        "people_count": len(people),
    }


def people_summary(
    *,
    limit: int = 8,
    data_dir: Path | str | None = None,
    refresh: bool = False,
    sync_from_db: bool = True,
    include_memories: bool = True,
) -> str:
    """Compact one-line relationship overview for chat/agent context."""
    graph = load_graph(
        data_dir=data_dir,
        refresh=refresh,
        sync_from_db=sync_from_db,
        include_memories=include_memories,
    )
    people = human_people(graph.get("people"))[: max(1, int(limit))]
    if not people:
        return "없음"
    parts: list[str] = []
    for person in people:
        name = str(person.get("display_name") or "")
        rel = person.get("relationship") or {}
        label = str(rel.get("label") or "미분류")
        rooms = person.get("rooms") or []
        group_note = "·단체" if rooms and all(r.get("is_group") for r in rooms) else ""
        extra_aliases = [
            alias
            for alias in (person.get("aliases") or [])
            if _normalize(alias)
            and _normalize(alias) not in {_normalize(name), _normalize(str(person.get("canonical_name") or ""))}
        ]
        alias_note = f"/{','.join(extra_aliases[:2])}" if extra_aliases else ""
        parts.append(f"{name}({label}{group_note}{alias_note})")
    return ", ".join(parts)


def clear_graph(data_dir: Path | str | None = None) -> None:
    """Remove the consolidated people directory (used by reset)."""
    import shutil

    target = people_dir(data_dir)
    with _LOCK:
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
