"""NAVER Map-only place search and verification regression tests."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from backend import db, routing


@pytest.fixture(autouse=True)
def _reset_place_state(monkeypatch):
    routing._PLACE_CACHE.clear()
    routing._REV_GEOCODE_CACHE.clear()
    monkeypatch.setattr(routing, "_NETWORK_DOWN_UNTIL", 0.0)
    yield
    routing._PLACE_CACHE.clear()


def test_parse_naver_local_items_strips_markup_and_scales_coords():
    payload = {
        "items": [
            {
                "title": "<b>천안역</b> 경부선",
                "link": "https://map.naver.com",
                "category": "기차역",
                "address": "충청남도 천안시 동남구 대흥동 57-1",
                "roadAddress": "충청남도 천안시 동남구 대흥로 239",
                "mapx": "1271464289",
                "mapy": "368102414",
            }
        ]
    }

    places = routing._parse_naver_local_items(payload)

    assert len(places) == 1
    place = places[0]
    assert place["name"] == "천안역 경부선"
    assert place["address"] == "충청남도 천안시 동남구 대흥로 239"
    assert place["category"] == "기차역"
    assert place["lat"] == pytest.approx(36.8102414)
    assert place["lng"] == pytest.approx(127.1464289)
    assert place["source"] == "naver"


def test_extract_naver_mobile_places_parses_streaming_state():
    html_text = """
    <script>window.__RQ_STREAMING_STATE__ = []</script>
    <script>
      window.__RQ_STREAMING_STATE__.push({"queries":[{"state":{"data":{"items":[
        {"id":1,"name":"천안역 경부선","category":"기차역","roadAddress":"충청남도 천안시 동남구 대흥로 239","latitude":36.8102414,"longitude":127.1464289},
        {"id":2,"name":"천안역 1호선","category":"지하철,전철","address":"충청남도 천안시 동남구 대흥동 57-1","latitude":36.8101972,"longitude":127.1464202}
      ]}}}]});
      window.__RQ_STREAMING_STATE__.push({"queries":[{"state":{"data":{"item":{"myLocation":true}}}}]});
    </script>
    """

    places = routing._extract_naver_mobile_places(html_text)

    assert [place["name"] for place in places] == ["천안역 경부선", "천안역 1호선"]
    assert places[0]["lat"] == pytest.approx(36.8102414)
    assert places[0]["address"] == "충청남도 천안시 동남구 대흥로 239"
    assert places[1]["address"] == "충청남도 천안시 동남구 대흥동 57-1"
    assert all(place["source"] == "naver" for place in places)


def test_search_places_returns_only_naver_results_and_never_fake_anchors(monkeypatch):
    fake_place = {
        "id": "12915584",
        "name": "교보문고 천안점",
        "address": "충청남도 천안시 동남구 만남로 43",
        "category": "서점",
        "lat": 36.8196593,
        "lng": 127.1553979,
        "source": "naver",
    }
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(routing, "_fetch_naver_places", lambda query, limit: [fake_place])

    places = routing.search_places("교보문고 천안", limit=5)

    assert places == [fake_place]

    # When NAVER Map cannot be reached, no local anchor or OSM fallback is shown.
    routing._PLACE_CACHE.clear()
    monkeypatch.setattr(
        routing,
        "_fetch_naver_places",
        lambda query, limit: (_ for _ in ()).throw(RuntimeError("network down")),
    )
    assert routing.search_places("천안역", limit=5) == []


def test_search_places_is_empty_in_mock_mode(monkeypatch):
    monkeypatch.setattr(routing, "place_validation_active", lambda: False)
    assert routing.search_places("천안역") == []


def test_resolve_naver_place_prefers_user_region_branch(monkeypatch):
    candidates = [
        {
            "name": "교보문고 광화문점",
            "address": "서울특별시 종로구 종로 1",
            "lat": 37.5708965,
            "lng": 126.9781271,
            "source": "naver",
        },
        {
            "name": "교보문고 천안점",
            "address": "충청남도 천안시 동남구 만남로 43",
            "lat": 36.8196593,
            "lng": 127.1553979,
            "source": "naver",
        },
    ]
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(
        routing,
        "_cached_naver_places",
        lambda query, limit=40: candidates if query == "교보문고" else [],
    )
    monkeypatch.setattr(routing, "_region_hint_for_coord", lambda near: "천안시")

    matched = routing.resolve_naver_place(
        "교보문고",
        near=routing.LOCATIONS["대학 캠퍼스"],
    )

    assert matched is not None
    assert matched["name"] == "교보문고 천안점"


def test_resolve_naver_place_rejects_unknown_place(monkeypatch):
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(
        routing,
        "_cached_naver_places",
        lambda query, limit=40: [
            {
                "name": "천안고속버스터미널",
                "address": "충청남도 천안시 동남구 만남로 43",
                "lat": 36.8196593,
                "lng": 127.1553979,
                "source": "naver",
            }
        ],
    )

    assert routing.resolve_naver_place("집 앞 헬스장") is None


def test_schedule_api_rejects_place_not_on_naver_map(client, reset_db, monkeypatch):
    reset_db()
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(routing, "resolve_naver_place", lambda name, near=None: None)

    response = client.post(
        "/api/schedule",
        json={
            "title": "운동",
            "date": db.today_str(),
            "start_time": "18:00",
            "end_time": "19:00",
            "location_name": "집 앞 헬스장",
            "flexibility": "SOFT",
        },
    )

    assert response.status_code == 400
    assert "네이버 지도" in response.json()["detail"]


def test_schedule_api_canonicalizes_real_naver_place(client, reset_db, monkeypatch):
    reset_db()
    real_place = {
        "name": "교보문고 천안점",
        "address": "충청남도 천안시 동남구 만남로 43",
        "lat": 36.8196593,
        "lng": 127.1553979,
        "source": "naver",
    }
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(
        routing,
        "resolve_naver_place",
        lambda name, near=None: real_place if name == "교보문고" else None,
    )

    response = client.post(
        "/api/schedule",
        json={
            "title": "인서누나 약속",
            "date": db.today_str(),
            "start_time": "18:00",
            "end_time": "19:00",
            "location_name": "교보문고",
            "flexibility": "SOFT",
            "lat": 0.0,
            "lng": 0.0,
        },
    )

    assert response.status_code == 200, response.text
    block = response.json()["block"]
    assert block["location_name"] == "교보문고 천안점"
    assert block["lat"] == pytest.approx(36.8196593)
    assert block["lng"] == pytest.approx(127.1553979)


def test_chat_new_appointment_holds_when_place_is_not_on_naver_map(
    client, reset_db, monkeypatch
):
    reset_db()
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(routing, "resolve_naver_place", lambda name, near=None: None)

    response = client.post(
        "/api/notifications/ingest",
        json={
            "package_name": "com.kakao.talk",
            "room_title": "민수",
            "sender": "민수",
            "text": "내일 오후 3시에 집 앞 헬스장에서 보자",
        },
    )

    assert response.status_code == 200, response.text
    decision = response.json()["decision"]
    assert decision["decision_type"] == "HOLD"
    assert "네이버 지도" in decision["reply_draft"]
    assert all(
        block.get("location_name") != "집 앞 헬스장"
        for block in decision.get("after_blocks") or []
    )


def test_live_decision_place_enforcement_rejects_unverified_place(monkeypatch):
    from backend.agent import deep_agent

    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(routing, "resolve_naver_place", lambda name, near=None: None)
    parsed = {
        "decision_type": "ACTION_PROPOSED",
        "after_blocks": [
            {
                "id": "blk_new",
                "title": "운동",
                "location_name": "집 앞 헬스장",
                "flexibility": "SOFT",
            }
        ],
        "reply_draft": "집 앞 헬스장에서 6시에 봐요",
    }

    ok, bad_place = deep_agent._enforce_naver_place_decision(parsed, [])

    assert ok is False
    assert bad_place == "집 앞 헬스장"


def test_live_decision_place_enforcement_canonicalizes_and_details(monkeypatch):
    from backend.agent import deep_agent

    real_place = {
        "name": "교보문고 천안점",
        "address": "충청남도 천안시 동남구 만남로 43 신세계백화점 천안아산점 B관 3층",
        "lat": 36.8196593,
        "lng": 127.1553979,
        "source": "naver",
    }
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(
        routing,
        "resolve_naver_place",
        lambda name, near=None: real_place if name == "교보문고" else None,
    )
    parsed = {
        "decision_type": "ACTION_PROPOSED",
        "after_blocks": [
            {
                "id": "blk_new",
                "title": "약속",
                "location_name": "교보문고",
                "flexibility": "SOFT",
            }
        ],
        "diff_summary": "새 일정 추가: 교보문고에서 만나요",
        "reply_draft": "내일 6시에 교보문고에서 봐요",
    }

    ok, bad_place = deep_agent._enforce_naver_place_decision(parsed, [])

    assert ok is True
    assert bad_place == ""
    block = parsed["after_blocks"][0]
    assert block["location_name"] == "교보문고 천안점"
    assert block["lat"] == pytest.approx(36.8196593)
    assert block["lng"] == pytest.approx(127.1553979)
    assert "교보문고 천안점 (충청남도 천안시 동남구 만남로 43" in parsed["reply_draft"]
    assert "교보문고 천안점 (충청남도 천안시 동남구 만남로 43" in parsed["diff_summary"]


def test_live_chat_place_text_detailed_and_hides_unknown_place(monkeypatch):
    from backend.agent import deep_agent

    real_place = {
        "name": "교보문고 천안점",
        "address": "충청남도 천안시 동남구 만남로 43 신세계백화점 천안아산점 B관 3층",
        "lat": 36.8196593,
        "lng": 127.1553979,
        "source": "naver",
    }
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(
        routing,
        "resolve_naver_place",
        lambda name, near=None: real_place if name == "교보문고" else None,
    )

    detailed = deep_agent._enforce_live_chat_places("내일 6시에 교보문고에서 만나요.")
    assert "교보문고 천안점 (충청남도 천안시 동남구 만남로 43" in detailed

    safe = deep_agent._enforce_live_chat_places("집 앞 헬스장에서 만나요.")
    assert "집 앞 헬스장" not in safe
    assert "네이버 지도" in safe


def test_chat_new_appointment_uses_canonical_naver_place(
    client, reset_db, monkeypatch
):
    reset_db()
    real_place = {
        "name": "교보문고 천안점",
        "address": "충청남도 천안시 동남구 만남로 43",
        "lat": 36.8196593,
        "lng": 127.1553979,
        "source": "naver",
    }
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(
        routing,
        "resolve_naver_place",
        lambda name, near=None: real_place if name == "교보문고" else None,
    )
    tomorrow = (
        datetime.fromisoformat(db.today_str()).date() + timedelta(days=1)
    ).isoformat()

    response = client.post(
        "/api/notifications/ingest",
        json={
            "package_name": "com.kakao.talk",
            "room_title": "인서누나",
            "sender": "인서누나",
            "text": "내일 오후 6시에 교보문고에서 보자",
        },
    )

    assert response.status_code == 200, response.text
    decision = response.json()["decision"]
    assert decision["decision_type"] == "ACTION_PROPOSED", decision
    created = [
        block
        for block in decision.get("after_blocks") or []
        if block.get("date") == tomorrow
        and block.get("flexibility") == "SOFT"
        and block.get("location_name") == "교보문고 천안점"
    ]
    assert created
    block = created[0]
    assert block["lat"] == pytest.approx(36.8196593)
    assert block["lng"] == pytest.approx(127.1553979)



def test_place_ai_extracts_vague_place_to_naver_query(monkeypatch):
    from backend.agent import place_ai

    place_ai.clear_cache()
    monkeypatch.setattr(place_ai, "is_enabled", lambda: True)
    monkeypatch.setattr(
        place_ai,
        "_invoke_json",
        lambda system, human: {
            "has_place": True,
            "place": "공주대 천안캠",
            "naver_query": "국립공주대학교 천안캠퍼스",
            "confidence": 0.94,
        },
    )

    info = place_ai.extract_place_info(
        "내일 6시에 공주대 천안캠에서 보자",
        near_label="천안시 서북구",
    )

    assert info is not None
    assert info["has_place"] is True
    assert info["naver_query"] == "국립공주대학교 천안캠퍼스"
    assert place_ai.rewrite_naver_query("공주대 천안캠") == "국립공주대학교 천안캠퍼스"


def test_resolve_naver_place_uses_ai_query_and_prefers_campus(monkeypatch):
    from backend.agent import place_ai

    candidates = [
        {
            "name": "국립공주대학교 천안캠퍼스 기초융합실습관",
            "address": "충청남도 천안시 서북구 천안대로 1223-24",
            "category": "대학교",
            "lat": 36.853392,
            "lng": 127.151387,
            "source": "naver",
        },
        {
            "name": "한솥도시락 공주대학교 천안캠퍼스점",
            "address": "충청남도 천안시 서북구 천안대로 1221",
            "category": "도시락,컵밥",
            "lat": 36.8502296,
            "lng": 127.1549352,
            "source": "naver",
        },
        {
            "name": "국립공주대학교 천안캠퍼스",
            "address": "충청남도 천안시 서북구 천안대로 1223-24",
            "category": "대학교",
            "lat": 36.8506431,
            "lng": 127.1505068,
            "source": "naver",
        },
    ]
    queries: list[str] = []

    def fake_fetch(query: str, limit: int):
        queries.append(query)
        return list(candidates) if "공주대" in query else []

    place_ai.clear_cache()
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(routing, "_fetch_naver_places", fake_fetch)
    monkeypatch.setattr(place_ai, "is_enabled", lambda: True)
    monkeypatch.setattr(
        place_ai,
        "extract_place_info",
        lambda text, context="", near_label="": {
            "has_place": True,
            "place": "공주대 천안캠",
            "naver_query": "국립공주대학교 천안캠퍼스",
            "confidence": 0.95,
        },
    )

    place = routing.resolve_naver_place("공주대 천안캠", near=(36.8506, 127.1505))

    assert place is not None
    assert place["name"] == "국립공주대학교 천안캠퍼스"
    assert any("국립공주대학교 천안캠퍼스" in query for query in queries)


def test_notification_appointment_uses_ai_place_extraction(
    client, reset_db, monkeypatch
):
    from backend.agent import place_ai

    reset_db()
    campus = {
        "name": "국립공주대학교 천안캠퍼스",
        "address": "충청남도 천안시 서북구 천안대로 1223-24",
        "category": "대학교",
        "lat": 36.8506431,
        "lng": 127.1505068,
        "source": "naver",
    }
    place_ai.clear_cache()
    monkeypatch.setattr(routing, "place_validation_active", lambda: True)
    monkeypatch.setattr(
        routing,
        "_fetch_naver_places",
        lambda query, limit: [campus] if "공주대" in query else [],
    )
    monkeypatch.setattr(place_ai, "is_enabled", lambda: True)
    monkeypatch.setattr(
        place_ai,
        "extract_place_info",
        lambda text, context="", near_label="": {
            "has_place": True,
            "place": "그 곳",
            "naver_query": "국립공주대학교 천안캠퍼스",
            "confidence": 0.92,
        },
    )
    tomorrow = (
        datetime.fromisoformat(db.today_str()).date() + timedelta(days=1)
    ).isoformat()

    response = client.post(
        "/api/notifications/ingest",
        json={
            "package_name": "com.kakao.talk",
            "room_title": "지언",
            "sender": "지언",
            "text": "내일 오후 6시에 그 곳에서 보자",
        },
    )

    assert response.status_code == 200, response.text
    decision = response.json()["decision"]
    assert decision["decision_type"] == "ACTION_PROPOSED", decision
    created = [
        block
        for block in decision.get("after_blocks") or []
        if block.get("date") == tomorrow
        and block.get("flexibility") == "SOFT"
        and block.get("location_name") == "국립공주대학교 천안캠퍼스"
    ]
    assert created
    assert created[0]["lat"] == pytest.approx(36.8506431)
