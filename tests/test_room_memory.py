from __future__ import annotations

import json
from pathlib import Path

from backend import db, room_memory
from backend.agent import tools


def _archive(
    tmp_path: Path,
    *,
    notif_id: str,
    room: str = "인서누나",
    sender: str = "인서누나",
    text: str,
    timestamp: str,
) -> dict:
    return room_memory.archive_notification(
        {
            "id": notif_id,
            "package_name": "com.kakao.talk",
            "room_title": room,
            "sender": sender,
            "text": text,
            "timestamp": timestamp,
        },
        data_dir=tmp_path,
    )


def _ingest(client, *, room: str, sender: str, text: str) -> dict:
    response = client.post(
        "/api/notifications/ingest",
        json={
            "package_name": "com.kakao.talk",
            "room_title": room,
            "sender": sender,
            "text": text,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["decision"]


def test_archive_creates_per_room_folder_and_is_idempotent(tmp_path: Path):
    first = _archive(
        tmp_path,
        notif_id="ntf_one",
        text="인서누나랑 내일 6시에 보자",
        timestamp="2026-12-19T13:00:00",
    )
    second = _archive(
        tmp_path,
        notif_id="ntf_one",
        text="인서누나랑 내일 6시에 보자",
        timestamp="2026-12-19T13:00:00",
    )

    assert first["folder"] == second["folder"]
    room_dir = tmp_path / "chat_rooms" / first["folder"]
    messages = [
        json.loads(line)
        for line in (room_dir / "messages.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(messages) == 1
    assert messages[0]["id"] == "ntf_one"
    assert messages[0]["room_title"] == "인서누나"

    meta = json.loads((room_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["room_title"] == "인서누나"
    assert meta["message_count"] == 1
    assert meta["participants"] == ["인서누나"]

    relationship = json.loads(
        (room_dir / "relationship.json").read_text(encoding="utf-8")
    )
    assert relationship["type"] == "friend"
    assert relationship["label"] == "친구"
    assert relationship["assistance"]["guidance"]


def test_room_folders_are_isolated_and_path_safe(tmp_path: Path):
    evil = _archive(
        tmp_path,
        notif_id="ntf_evil",
        room="../evil/room",
        sender="x",
        text="hello",
        timestamp="2026-12-19T13:00:00",
    )
    other = _archive(
        tmp_path,
        notif_id="ntf_other",
        room="민수",
        sender="민수",
        text="농구할래?",
        timestamp="2026-12-19T13:01:00",
    )

    root = (tmp_path / "chat_rooms").resolve()
    assert (root / evil["folder"]).resolve().is_relative_to(root)
    assert evil["folder"] != other["folder"]
    assert not (tmp_path / "evil").exists()
    assert sorted(p.name for p in root.iterdir()) == sorted(
        [evil["folder"], other["folder"]]
    )


def test_relationship_inference_distinguishes_people_and_services():
    family = room_memory.infer_relationship("엄마", [], memories=[])
    assert family["type"] == "family"
    assert family["is_group"] is False
    assert family["tone"] == "casual"

    partner = room_memory.infer_relationship("여자친구", [], memories=[])
    assert partner["type"] == "partner"

    coworker = room_memory.infer_relationship("김팀장님", [], memories=[])
    assert coworker["type"] == "coworker"
    assert coworker["tone"] == "polite"

    club = room_memory.infer_relationship(
        "풋살동아리",
        [{"sender": "민수", "text": "내일 보자"}],
        memories=[],
    )
    assert club["type"] == "school"
    assert club["is_group"] is True
    assert club["assistance"]["style"] == "cautious"

    service = room_memory.infer_relationship("토스", [], memories=[])
    assert service["type"] == "service"
    assert service["assistance"]["intervene"] == "info_only"

    memory_friend = room_memory.infer_relationship(
        "민수",
        [],
        memories=[{"category": "인맥", "fact": "민수는 고등학교 친구야"}],
    )
    assert memory_friend["type"] == "friend"
    assert any("장기 기억" in reason for reason in memory_friend["reasons"])

    honorific_friend = room_memory.infer_relationship(
        "인서누나",
        [],
        memories=[{"category": "인맥", "fact": "인서누나는 교회 친구야"}],
    )
    assert honorific_friend["type"] == "friend"

    family_from_memory = room_memory.infer_relationship(
        "인서",
        [],
        memories=[{"category": "가족", "fact": "인서는 내 누나야"}],
    )
    assert family_from_memory["type"] == "family"

    cautious_friend = room_memory.infer_relationship("하늘", [], memories=[])
    assert cautious_friend["type"] == "friend"
    assert cautious_friend["confidence"] < 0.5
    assert cautious_friend["assistance"]["style"] == "cautious"

    group = room_memory.infer_relationship(
        "대화방",
        [{"sender": "A", "text": "hi"}, {"sender": "B", "text": "hello"}],
        memories=[],
    )
    assert group["type"] == "group"
    assert group["is_group"] is True


def test_rag_search_and_context_reads_room_folder(tmp_path: Path):
    _archive(
        tmp_path,
        notif_id="ntf_one",
        text="나 교보문고 더 늦게 갈 것 같애",
        timestamp="2026-12-19T13:00:00",
    )
    _archive(
        tmp_path,
        notif_id="ntf_two",
        text="한 여섯시?",
        timestamp="2026-12-19T13:05:00",
    )
    _archive(
        tmp_path,
        notif_id="ntf_three",
        text="응 좋아",
        timestamp="2026-12-19T13:10:00",
    )
    _archive(
        tmp_path,
        notif_id="ntf_other",
        room="민수",
        sender="민수",
        text="교보문고에서 보자",
        timestamp="2026-12-19T13:11:00",
    )

    result = room_memory.search_room_memory(
        "인서누나",
        "교보문고 약속",
        limit=2,
        sync_from_db=False,
        data_dir=tmp_path,
    )
    assert result["exists"] is True
    assert result["count"] >= 1
    assert "교보문고" in result["hits"][0]["text"]
    assert result["hits"][0]["sender"] == "인서누나"
    assert result["relationship"]["type"] == "friend"
    assert result["folder"]

    other = room_memory.search_room_memory(
        "민수",
        "교보문고",
        sync_from_db=False,
        data_dir=tmp_path,
    )
    assert other["count"] == 1
    assert other["hits"][0]["room_title"] == "민수"

    context = room_memory.build_room_context(
        "인서누나",
        "교보문고",
        recent_limit=1,
        rag_limit=2,
        sync_from_db=False,
        data_dir=tmp_path,
    )
    assert "교보문고" in context["context"]
    assert "관련 과거 대화(RAG)" in context["context"]
    assert "관계: 친구" in context["context"]
    assert context["relationship"]["type"] == "friend"


def test_chat_rooms_api_and_manual_relationship(client):
    _ingest(client, room="인서누나", sender="인서누나", text="내일 6시에 보자")

    listing = client.get("/api/chat-rooms")
    assert listing.status_code == 200, listing.text
    rooms = listing.json()["rooms"]
    room = next(item for item in rooms if item["room_title"] == "인서누나")
    assert room["relationship"]["type"] == "friend"
    assert room["message_count"] == 1
    assert room["folder"]

    detail = client.get("/api/chat-rooms/detail", params={"room_title": "인서누나"})
    assert detail.status_code == 200, detail.text
    detail_json = detail.json()
    assert detail_json["ok"] is True
    assert detail_json["messages"][-1]["text"] == "내일 6시에 보자"
    assert detail_json["relationship"]["source"] == "inferred"

    search = client.get(
        "/api/chat-rooms/search",
        params={"room_title": "인서누나", "q": "6시"},
    )
    assert search.status_code == 200, search.text
    assert search.json()["count"] >= 1

    updated = client.put(
        "/api/chat-rooms/relationship",
        params={"room_title": "인서누나"},
        json={"type": "family", "tone": "polite"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["relationship"]["type"] == "family"
    assert updated.json()["relationship"]["source"] == "manual"
    assert updated.json()["relationship"]["tone"] == "polite"

    _ingest(client, room="인서누나", sender="인서누나", text="6시 반에 보자")
    detail_after = client.get(
        "/api/chat-rooms/detail", params={"room_title": "인서누나"}
    ).json()
    assert len(detail_after["messages"]) == 2
    assert detail_after["relationship"]["type"] == "family"
    assert detail_after["relationship"]["tone"] == "polite"
    assert detail_after["relationship"]["source"] == "manual"

    bad = client.put(
        "/api/chat-rooms/relationship",
        params={"room_title": "인서누나"},
        json={"type": "boss"},
    )
    assert bad.status_code == 400

    missing = client.get(
        "/api/chat-rooms/detail", params={"room_title": "없는방"}
    )
    assert missing.status_code == 404


def test_agent_tools_expose_relationship_and_rag(client):
    _ingest(client, room="하늘", sender="하늘", text="나 교보문고 더 늦게 갈 것 같애")
    _ingest(client, room="하늘", sender="하늘", text="한 여섯시?")

    history_fn = tools.get_conversation_history.func
    assert history_fn is not None
    history = history_fn(room_title="하늘", limit=5, query="교보문고")
    assert history["relationship"]["type"] == "friend"
    assert history["room_folder"]
    assert history["rag_hits"]
    assert "대화방 기억" in history["rag_context"]

    search_fn = tools.search_room_memory.func
    assert search_fn is not None
    search = search_fn(room_title="하늘", query="교보문고", limit=3)
    assert search["count"] >= 1
    assert any("교보문고" in hit["text"] for hit in search["hits"])
    assert search["relationship"]["type"] == "friend"


def test_reset_clears_chat_room_folders(client):
    _ingest(client, room="인서누나", sender="인서누나", text="내일 6시에 보자")
    root = db.get_user_data_dir() / "chat_rooms"
    assert root.exists()
    assert any(root.iterdir())

    client.post("/api/reset").raise_for_status()
    assert not root.exists() or not any(root.iterdir())
