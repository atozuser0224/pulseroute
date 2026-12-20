from __future__ import annotations

import pytest

from backend import db, hooks_store, routing


STATION_LAT = 36.819
STATION_LNG = 127.156
METERS_PER_DEG_LAT = 111_195.0


def _lat_offset(meters: float) -> float:
    return STATION_LAT + meters / METERS_PER_DEG_LAT


def _post_location(client, **body):
    response = client.post("/api/location", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _location_events() -> list[dict]:
    return [
        event
        for event in hooks_store.list_hook_events(limit=100)
        if event["event_type"] == "location.updated"
    ]


def test_first_location_uses_explicit_label_and_enqueues_hook(client):
    payload = _post_location(
        client, lat=STATION_LAT, lng=STATION_LNG, accuracy=10, label="천안역"
    )

    assert payload["moved"] is True
    assert payload["user_location"]["label"] == "천안역"
    stored = db.get_device_location()
    assert stored is not None
    assert stored["label"] == "천안역"
    events = _location_events()
    assert len(events) == 1
    assert events[0]["source"] == "api.location"
    assert events[0]["payload"]["label"] == "천안역"


def test_nearby_update_reuses_label_without_reverse_geocode(client, monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("reverse_geocode_naver must not be called for nearby update")

    _post_location(client, lat=STATION_LAT, lng=STATION_LNG, accuracy=10, label="천안역")
    assert len(_location_events()) == 1
    monkeypatch.setattr(routing, "reverse_geocode_naver", fail)

    payload = _post_location(client, lat=36.8197, lng=127.1565, accuracy=8)

    assert payload["moved"] is False
    assert payload["user_location"]["label"] == "천안역"
    stored = db.get_device_location()
    assert stored is not None
    assert stored["label"] == "천안역"
    assert len(_location_events()) == 1


def test_far_update_calls_reverse_geocode_and_emits_hook(client, monkeypatch):
    calls: list[tuple[float, float]] = []

    def fake_reverse_geocode(lat: float, lng: float) -> str:
        calls.append((lat, lng))
        return "신부동"

    _post_location(client, lat=STATION_LAT, lng=STATION_LNG, accuracy=10, label="천안역")
    assert len(_location_events()) == 1
    monkeypatch.setattr(routing, "reverse_geocode_naver", fake_reverse_geocode)

    far_lat, far_lng = 36.828, 127.156
    payload = _post_location(client, lat=far_lat, lng=far_lng, accuracy=12)

    assert payload["moved"] is True
    assert payload["user_location"]["label"] == "신부동"
    stored = db.get_device_location()
    assert stored is not None
    assert stored["label"] == "신부동"
    assert stored["lat"] == pytest.approx(far_lat)
    assert stored["lng"] == pytest.approx(far_lng)
    assert stored["accuracy"] == pytest.approx(12.0)
    assert stored["updated_at"]
    assert calls == [(far_lat, far_lng)]
    events = _location_events()
    assert len(events) == 2
    assert events[0]["payload"]["label"] == "신부동"
    assert events[0]["payload"]["previous_label"] == "천안역"


def test_nearby_explicit_label_change_emits_hook(client, monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("reverse_geocode_naver must not be called for explicit label")

    _post_location(client, lat=STATION_LAT, lng=STATION_LNG, accuracy=10, label="천안역")
    assert len(_location_events()) == 1
    monkeypatch.setattr(routing, "reverse_geocode_naver", fail)

    payload = _post_location(client, lat=36.8182, lng=127.1552, accuracy=9, label="터미널")

    assert payload["moved"] is True
    assert payload["user_location"]["label"] == "터미널"
    stored = db.get_device_location()
    assert stored is not None
    assert stored["label"] == "터미널"
    assert stored["lat"] == pytest.approx(36.8182)
    assert stored["lng"] == pytest.approx(127.1552)
    assert stored["accuracy"] == pytest.approx(9.0)
    assert stored["updated_at"]
    events = _location_events()
    assert len(events) == 2
    assert events[0]["payload"]["label"] == "터미널"
    assert events[0]["payload"]["previous_label"] == "천안역"


def test_gradual_movement_refreshes_label_once_anchor_distance_exceeded(
    client, monkeypatch
):
    calls: list[tuple[float, float]] = []

    def fake_reverse_geocode(lat: float, lng: float) -> str:
        calls.append((lat, lng))
        return "신부동"

    first = _post_location(
        client, lat=STATION_LAT, lng=STATION_LNG, accuracy=10, label="천안역"
    )
    assert first["moved"] is True
    assert len(_location_events()) == 1

    monkeypatch.setattr(routing, "reverse_geocode_naver", fake_reverse_geocode)

    step50 = _post_location(
        client, lat=_lat_offset(50), lng=STATION_LNG, accuracy=8
    )
    assert step50["moved"] is False
    assert step50["user_location"]["label"] == "천안역"
    assert calls == []
    assert len(_location_events()) == 1
    stored = db.get_device_location()
    assert stored["label_lat"] == pytest.approx(STATION_LAT)
    assert stored["label_lng"] == pytest.approx(STATION_LNG)

    step100 = _post_location(
        client, lat=_lat_offset(100), lng=STATION_LNG, accuracy=8
    )
    assert step100["moved"] is False
    assert step100["user_location"]["label"] == "천안역"
    assert calls == []
    assert len(_location_events()) == 1

    step170 = _post_location(
        client, lat=_lat_offset(170), lng=STATION_LNG, accuracy=8
    )
    assert step170["moved"] is True
    assert step170["user_location"]["label"] == "신부동"
    assert len(calls) == 1
    assert calls[0] == pytest.approx((_lat_offset(170), STATION_LNG))
    stored = db.get_device_location()
    assert stored["label"] == "신부동"
    assert stored["label_lat"] == pytest.approx(_lat_offset(170))
    assert stored["label_lng"] == pytest.approx(STATION_LNG)
    assert stored["label_at"]
    events = _location_events()
    assert len(events) == 2
    assert events[0]["payload"]["label"] == "신부동"
    assert events[0]["payload"]["previous_label"] == "천안역"


def test_stationary_oscillation_does_not_geocode_or_emit_extra_hooks(
    client, monkeypatch
):
    def fail(*_args, **_kwargs):
        raise AssertionError("reverse_geocode_naver must not be called when oscillating")

    _post_location(client, lat=STATION_LAT, lng=STATION_LNG, accuracy=10, label="천안역")
    assert len(_location_events()) == 1
    monkeypatch.setattr(routing, "reverse_geocode_naver", fail)

    oscillation = [
        (_lat_offset(20), STATION_LNG + 0.0002),
        (_lat_offset(-25), STATION_LNG - 0.0002),
        (_lat_offset(35), STATION_LNG + 0.0001),
        (_lat_offset(-10), STATION_LNG - 0.0001),
        (_lat_offset(60), STATION_LNG),
    ]
    for lat, lng in oscillation:
        payload = _post_location(client, lat=lat, lng=lng, accuracy=6)
        assert payload["moved"] is False
        assert payload["user_location"]["label"] == "천안역"

    stored = db.get_device_location()
    assert stored["label"] == "천안역"
    assert stored["label_lat"] == pytest.approx(STATION_LAT)
    assert stored["label_lng"] == pytest.approx(STATION_LNG)
    assert len(_location_events()) == 1


def test_legacy_record_without_anchor_fields_reuses_nearby_label(
    client, monkeypatch
):
    def fail(*_args, **_kwargs):
        raise AssertionError("reverse_geocode_naver must not be called for legacy anchor")

    _post_location(client, lat=STATION_LAT, lng=STATION_LNG, accuracy=10, label="천안역")
    assert len(_location_events()) == 1

    # Overwrite with a legacy-shaped record lacking anchor fields.
    legacy = db.set_device_location(
        lat=STATION_LAT, lng=STATION_LNG, accuracy=10, label="천안역"
    )
    assert legacy["label_lat"] is None
    assert legacy["label_lng"] is None
    assert legacy["label_at"] is None
    monkeypatch.setattr(routing, "reverse_geocode_naver", fail)

    payload = _post_location(client, lat=_lat_offset(40), lng=STATION_LNG, accuracy=8)

    assert payload["moved"] is False
    assert payload["user_location"]["label"] == "천안역"
    stored = db.get_device_location()
    assert stored["label"] == "천안역"
    assert stored["label_lat"] == pytest.approx(STATION_LAT)
    assert stored["label_lng"] == pytest.approx(STATION_LNG)
    assert stored["label_at"]
    assert len(_location_events()) == 1


def test_stale_label_refreshes_even_when_nearby(client, monkeypatch):
    calls: list[tuple[float, float]] = []

    def fake_reverse_geocode(lat: float, lng: float) -> str:
        calls.append((lat, lng))
        return "신부동"

    _post_location(client, lat=STATION_LAT, lng=STATION_LNG, accuracy=10, label="천안역")
    assert len(_location_events()) == 1
    db.set_device_location(
        lat=STATION_LAT,
        lng=STATION_LNG,
        accuracy=10,
        label="천안역",
        label_lat=STATION_LAT,
        label_lng=STATION_LNG,
        label_at="2000-01-01T00:00:00",
    )
    monkeypatch.setattr(routing, "reverse_geocode_naver", fake_reverse_geocode)

    payload = _post_location(client, lat=_lat_offset(100), lng=STATION_LNG, accuracy=8)

    assert payload["moved"] is True
    assert payload["user_location"]["label"] == "신부동"
    assert len(calls) == 1
    stored = db.get_device_location()
    assert stored["label_lat"] == pytest.approx(_lat_offset(100))
    assert stored["label_lat"] != pytest.approx(STATION_LAT)
    assert len(_location_events()) == 2
