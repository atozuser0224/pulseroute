from __future__ import annotations

import uuid
from contextlib import contextmanager

from backend.config import settings


@contextmanager
def _override_settings(**changes):
    previous = {key: getattr(settings, key) for key in changes}
    for key, value in changes.items():
        setattr(settings, key, value)
    try:
        yield
    finally:
        for key, value in previous.items():
            setattr(settings, key, value)


def _register(client) -> dict:
    response = client.post(
        "/api/auth/register",
        json={
            "username": f"auth_{uuid.uuid4().hex[:8]}",
            "password": "secret123",
            "display_name": "Auth Tester",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token"]
    return body


def test_auth_disabled_allows_state_without_credentials(client):
    with _override_settings(AUTH_REQUIRED=False):
        response = client.get("/api/state")

    assert response.status_code == 200, response.text
    assert "schedule_blocks" in response.json()


def test_auth_required_protects_api_and_accepts_bearer_token(client):
    with _override_settings(AUTH_REQUIRED=True):
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {"ok": True}

        unauthenticated = client.get("/api/state")
        assert unauthenticated.status_code == 401

        events = client.get("/api/events")
        assert events.status_code == 401

        registered = _register(client)
        token = registered["token"]

        state = client.get("/api/state", headers={"Authorization": f"Bearer {token}"})
        assert state.status_code == 200, state.text
        assert "schedule_blocks" in state.json()

        # Query-string tokens are only honored on the SSE endpoint.
        query_token = client.get(f"/api/state?token={token}")
        assert query_token.status_code == 401


def test_auth_required_hook_trigger_checks_shared_secret(client):
    payload = {"event_type": "external.regression_test", "payload": {"ping": True}}
    with _override_settings(AUTH_REQUIRED=True, HOOK_SHARED_SECRET="regression-hook-secret"):
        missing = client.post("/api/hooks/trigger", json=payload)
        assert missing.status_code == 401

        wrong = client.post(
            "/api/hooks/trigger",
            json=payload,
            headers={"X-Hook-Secret": "not-the-secret"},
        )
        assert wrong.status_code == 401

        accepted = client.post(
            "/api/hooks/trigger",
            json=payload,
            headers={"X-Hook-Secret": "regression-hook-secret"},
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["event"]["event_type"] == "external.regression_test"

    with _override_settings(AUTH_REQUIRED=True, HOOK_SHARED_SECRET=""):
        unset = client.post(
            "/api/hooks/trigger",
            json=payload,
            headers={"X-Hook-Secret": ""},
        )
        assert unset.status_code == 401

    with _override_settings(AUTH_REQUIRED=False, HOOK_SHARED_SECRET="regression-hook-secret"):
        missing = client.post("/api/hooks/trigger", json=payload)
        assert missing.status_code == 401

        wrong = client.post(
            "/api/hooks/trigger",
            json=payload,
            headers={"X-Hook-Secret": "wrong"},
        )
        assert wrong.status_code == 401

        accepted = client.post(
            "/api/hooks/trigger",
            json=payload,
            headers={"X-Hook-Secret": "regression-hook-secret"},
        )
        assert accepted.status_code == 200, accepted.text


def test_security_headers_are_present(client):
    with _override_settings(AUTH_REQUIRED=True):
        ok = client.get("/api/health")
        assert ok.status_code == 200
        assert ok.headers["x-content-type-options"] == "nosniff"
        assert ok.headers["x-frame-options"] == "DENY"
        assert ok.headers["referrer-policy"] == "strict-origin-when-cross-origin"

        rejected = client.get("/api/state")
        assert rejected.status_code == 401
        assert rejected.headers["x-content-type-options"] == "nosniff"
        assert rejected.headers["x-frame-options"] == "DENY"
        assert rejected.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_cors_origin_settings_parsing():
    with _override_settings(CORS_ORIGINS="*"):
        assert settings.cors_allow_all is True
        assert settings.cors_origins_list == []

    with _override_settings(CORS_ORIGINS="https://a.example, https://b.example , "):
        assert settings.cors_allow_all is False
        assert settings.cors_origins_list == ["https://a.example", "https://b.example"]

    with _override_settings(CORS_ORIGINS=""):
        assert settings.cors_allow_all is False
        assert settings.cors_origins_list == []


def test_cors_preflight_is_not_blocked_by_auth(client):
    with _override_settings(AUTH_REQUIRED=True):
        response = client.options(
            "/api/state",
            headers={
                "Origin": "https://example.invalid",
                "Access-Control-Request-Method": "POST",
            },
        )

    assert response.status_code != 401
