from __future__ import annotations

import json
from pathlib import Path

from backend import db, people_graph, room_memory
from backend.agent import deep_agent, tools


def _archive(
    tmp_path: Path,
    *,
    notif_id: str,
    room: str,
    sender: str,
    text: str,
    timestamp: str,
) -> None:
    room_memory.archive_notification(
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


def _seed_people_rooms(tmp_path: Path) -> None:
    _archive(
        tmp_path,
        notif_id="ntf_1",
        room="인서누나",
        sender="인서누나",
        text="나 교보문고 더 늦게 갈 것 같애",
        timestamp="2026-12-19T13:00:00",
    )
    _archive(
        tmp_path,
        notif_id="ntf_2",
        room="풋살동아리",
        sender="인서",
        text="토요일 풋살 가능?",
        timestamp="2026-12-19T14:00:00",
    )
    _archive(
        tmp_path,
        notif_id="ntf_3",
        room="풋살동아리",
        sender="민수",
        text="나도 돼",
        timestamp="2026-12-19T14:05:00",
    )
    _archive(
        tmp_path,
        notif_id="ntf_4",
        room="김팀장님",
        sender="김팀장님",
        text="내일 회의 10시에 봐요",
        timestamp="2026-12-19T15:00:00",
    )
    _archive(
        tmp_path,
        notif_id="ntf_5",
        room="엄마",
        sender="엄마",
        text="저녁 먹었니",
        timestamp="2026-12-19T16:00:00",
    )
    _archive(
        tmp_path,
        notif_id="ntf_6",
        room="토스",
        sender="토스",
        text="결제 승인 12,000원",
        timestamp="2026-12-19T16:30:00",
    )


def _ingest(client, *, room: str, sender: str, text: str) -> None:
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


def _done_payload(sse_text: str) -> dict:
    for block in sse_text.split("\n\n"):
        if "event: done" not in block:
            continue
        for line in block.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    raise AssertionError("done event missing")


def _find_person(people: list[dict], name: str) -> dict:
    return next(
        person
        for person in people
        if person["display_name"] == name
        or name in (person.get("aliases") or [])
    )


def test_people_graph_merges_aliases_across_rooms(tmp_path: Path):
    _seed_people_rooms(tmp_path)

    graph = people_graph.build_graph(
        data_dir=tmp_path,
        sync_from_db=False,
        include_memories=False,
    )
    people = graph["people"]
    assert graph["people_count"] == 5
    assert (tmp_path / "people" / "contacts.json").exists()

    inseo = _find_person(people, "인서누나")
    assert inseo["display_name"] == "인서누나"
    assert "인서" in inseo["aliases"]
    assert {room["room_title"] for room in inseo["rooms"]} == {
        "인서누나",
        "풋살동아리",
    }
    assert inseo["relationship"]["type"] == "friend"

    minsu = _find_person(people, "민수")
    assert minsu["relationship"]["type"] == "school"
    assert minsu["relationship"]["source"] == "group_context"
    assert minsu["message_count"] == 1

    assert _find_person(people, "김팀장님")["relationship"]["type"] == "coworker"
    assert _find_person(people, "엄마")["relationship"]["type"] == "family"
    assert _find_person(people, "토스")["relationship"]["type"] == "service"

    stored = json.loads(
        (tmp_path / "people" / "contacts.json").read_text(encoding="utf-8")
    )
    assert stored["people_count"] == 5


def test_people_resolve_vague_mentions(tmp_path: Path):
    _seed_people_rooms(tmp_path)
    people_graph.build_graph(
        data_dir=tmp_path,
        sync_from_db=False,
        include_memories=False,
    )

    for query in ("인서누나", "인서", "누나", "인서누아"):
        result = people_graph.resolve_person(
            query,
            data_dir=tmp_path,
            sync_from_db=False,
            include_memories=False,
        )
        assert result["resolved"] is not None, query
        assert result["resolved"]["display_name"] == "인서누나", query
        assert result["ambiguous"] is False, query
        if query == "인서누아":
            assert result["candidates"][0]["matched_on"] == "fuzzy"

    friend_query = people_graph.resolve_person(
        "그 친구",
        data_dir=tmp_path,
        sync_from_db=False,
        include_memories=False,
    )
    assert friend_query["resolved"] is not None
    assert friend_query["resolved"]["display_name"] == "인서누나"
    assert friend_query["candidates"][0]["matched_on"] == "relationship"

    missing = people_graph.resolve_person(
        "없는사람",
        data_dir=tmp_path,
        sync_from_db=False,
        include_memories=False,
    )
    assert missing["resolved"] is None
    assert missing["candidates"] == []
    assert missing["people_count"] == 5

    recent = people_graph.resolve_person(
        "",
        limit=3,
        data_dir=tmp_path,
        sync_from_db=False,
        include_memories=False,
    )
    assert recent["resolved"] is None
    assert len(recent["candidates"]) == 3


def test_people_graph_api_memory_and_manual_override(client):
    _ingest(client, room="민수", sender="민수", text="농구할래?")
    db.upsert_user_memory(category="인맥", fact="민수는 고등학교 친구야")
    _ingest(client, room="인서누나", sender="인서누나", text="내일 6시에 보자")

    listing = client.get("/api/people")
    assert listing.status_code == 200, listing.text
    graph = listing.json()
    assert graph["ok"] is True
    people = graph["people"]
    minsu = _find_person(people, "민수")
    assert minsu["relationship"]["type"] == "friend"
    assert any("고등학교 친구" in fact for fact in minsu["memory_facts"])

    resolved = client.get("/api/people/resolve", params={"q": "민수"})
    assert resolved.status_code == 200, resolved.text
    resolved_json = resolved.json()
    assert resolved_json["resolved"]["display_name"] == "민수"
    assert resolved_json["confidence"] == 1.0

    missing = client.get("/api/people/resolve", params={"q": "없는사람"})
    assert missing.status_code == 200
    assert missing.json()["resolved"] is None

    updated = client.put(
        "/api/chat-rooms/relationship",
        params={"room_title": "인서누나"},
        json={"type": "family", "tone": "polite"},
    )
    assert updated.status_code == 200, updated.text
    refreshed = client.post("/api/people/refresh")
    assert refreshed.status_code == 200, refreshed.text
    inseo = _find_person(refreshed.json()["people"], "인서누나")
    assert inseo["relationship"]["type"] == "family"
    assert inseo["relationship"]["source"] == "manual"
    assert inseo["relationship"]["tone"] == "polite"

    snapshot = deep_agent._build_lambda_context_snapshot()
    assert "주변 인물:" in snapshot
    assert "민수" in snapshot


def test_chat_people_summary_is_pretty(client):
    _ingest(client, room="인서누나", sender="인서누나", text="내일 6시에 보자")
    _ingest(client, room="풋살동아리", sender="민수", text="나도 돼")
    db.upsert_user_memory(category="인맥", fact="인서누나는 교회 친구야")
    client.get("/api/people?refresh=true").raise_for_status()

    response = client.post("/api/chat/stream", json={"message": "내 인간관계 보여줘"})
    assert response.status_code == 200, response.text
    done = _done_payload(response.text)
    message = done["message"]
    content = message["content"]
    assert "정리된 주변 인물" in content
    assert "인서누나" in content
    assert "민수" in content
    assert "교회 친구야" in content
    assert any(event.get("tool") == "resolve_person" for event in message["tool_events"])
    assert not done.get("phone_control")
    assert done.get("phone_use_task") is None


def test_resolve_person_tool_and_reset(client):
    _ingest(client, room="민수", sender="민수", text="농구할래?")
    db.upsert_user_memory(category="인맥", fact="민수는 고등학교 친구야")

    client.get("/api/people").raise_for_status()
    people_dir = db.get_user_data_dir() / "people"
    assert (people_dir / "contacts.json").exists()

    fn = getattr(tools.resolve_person, "func", None)
    assert fn is not None
    result = fn(query="민수")
    assert result["resolved"]["display_name"] == "민수"
    assert result["resolved"]["relationship"]["type"] == "friend"

    client.post("/api/reset").raise_for_status()
    assert not people_dir.exists() or not any(people_dir.iterdir())
