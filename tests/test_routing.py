from __future__ import annotations

from backend import routing
from backend.config import settings


def test_mock_route_is_repeatable_and_has_consumer_route_shape(monkeypatch):
    assert settings.ROUTING_MODE == "mock"

    def no_network(*_args, **_kwargs):
        raise AssertionError("mock routing must not make HTTP requests")

    monkeypatch.setattr(routing, "_live_route", no_network)
    monkeypatch.setattr(routing, "_client", no_network)

    first = routing.calculate_naver_route("천안역", "신부동 터미널", mode="TAXI")
    second = routing.calculate_naver_route("천안역", "신부동 터미널", mode="TAXI")

    assert first == second
    assert first["origin"] == "천안역"
    assert first["destination"] == "신부동 터미널"
    assert first["mode"] == "TAXI"
    assert first["source"] == "mock"
    assert first["duration_minutes"] > 0
    assert first["distance_km"] > 0
    assert first["origin_coord"].keys() == {"lat", "lng"}
    assert first["dest_coord"].keys() == {"lat", "lng"}
    assert len(first["path"]) >= 2
    assert isinstance(first["summary"], str) and first["summary"]
    assert isinstance(first["guide_steps"], list)
