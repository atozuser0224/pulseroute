"""Push delivery abstraction: per-user device tokens plus an optional HTTP relay.

The concrete provider is intentionally pluggable. Set ``PUSH_WEBHOOK_URL`` to a
relay (for example an FCM/APNs fan-out service or a self-hosted notifier) and
every proactive alert is forwarded with the registered tokens. Without a relay
the app keeps working through the existing polling endpoint.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

import httpx

from backend import db
from backend.config import settings

LOGGER = logging.getLogger("pulseroute.push")


def _http_post(url: str, payload: dict[str, Any]) -> None:
    response = httpx.post(url, json=payload, timeout=5.0)
    response.raise_for_status()


def send_push_alert(
    alert: dict[str, Any],
    *,
    sender: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Fan out one proactive alert to registered tokens / webhook relay."""
    tokens = db.get_push_tokens()
    webhook = settings.PUSH_WEBHOOK_URL.strip()
    if not tokens and not webhook:
        return {"ok": True, "sent": 0, "skipped": "push_not_configured"}

    message = {
        "title": str(alert.get("title") or "하루 알림"),
        "body": str(alert.get("body") or ""),
        "kind": str(alert.get("kind") or ""),
        "alert_id": str(alert.get("id") or ""),
    }
    targets = tokens or [{"token": "", "platform": "webhook", "endpoint": ""}]
    deliver = sender or _http_post
    sent = 0
    errors: list[str] = []
    for target in targets:
        url = str(target.get("endpoint") or webhook).strip()
        if not url:
            errors.append("push endpoint missing")
            continue
        payload = {
            **message,
            "token": str(target.get("token") or ""),
            "platform": str(target.get("platform") or ""),
        }
        try:
            deliver(url, payload)
            sent += 1
        except Exception as exc:  # delivery must never break the agent cycle
            LOGGER.warning("push delivery failed: %s", exc)
            errors.append(f"{type(exc).__name__}: {exc}")
    return {"ok": not errors or sent > 0, "sent": sent, "errors": errors}
