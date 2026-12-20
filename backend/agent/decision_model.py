"""OpenGateway Decisions API client (typed judgments, no prose).

OpenGateway exposes ``POST /v1/decisions`` for decision models such as
``sionic-ai/jev-omni`` (default) and ``sionic-ai/decider-4b``.  The model returns probabilities and typed answers
(``noul`` = yes probability, ``choice`` = argmax option, ``score`` = rubric
expectation) instead of generated text.  Code keeps arithmetic, extraction and
hard safety invariants; the model replaces keyword/regex guesses for bounded
judgments such as intent, relationship type, and risk.

The client is deliberately fail-open: a timeout, invalid key, or malformed
response returns ``None`` so callers keep their deterministic fallback.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from backend.config import settings

LOGGER = logging.getLogger("pulseroute.decision_model")

_CACHE_TTL_SECONDS = 20.0
_CACHE_MAX_ENTRIES = 256

_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_STATS: dict[str, Any] = {
    "calls": 0,
    "successes": 0,
    "errors": 0,
    "cache_hits": 0,
    "input_tokens": 0,
    "last_latency_ms": 0,
    "last_model": "",
    "last_error": "",
}


@dataclass(frozen=True)
class DecisionResult:
    """Typed answer map returned by ``/v1/decisions``."""

    model: str
    answers: dict[str, dict[str, Any]] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    cached: bool = False

    def answer(self, key: str) -> dict[str, Any] | None:
        value = self.answers.get(key)
        return value if isinstance(value, dict) else None

    def choice(self, key: str, default: str = "") -> str:
        answer = self.answer(key) or {}
        raw = answer.get("choice")
        return str(raw) if raw is not None else default

    def choice_probability(self, key: str, option: str | None = None) -> float:
        answer = self.answer(key) or {}
        if str(answer.get("type") or "") != "choice":
            return 0.0
        target = option if option is not None else str(answer.get("choice") or "")
        probs = answer.get("probabilities") or {}
        try:
            return float(probs.get(target) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    def noul(self, key: str, default: float = 0.0) -> float:
        answer = self.answer(key) or {}
        raw = answer.get("noul")
        if raw is None:
            return float(default)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return float(default)

    def score(self, key: str, default: float = 0.0) -> float:
        answer = self.answer(key) or {}
        raw = answer.get("score")
        if raw is None:
            return float(default)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return float(default)

    def confidence(self, key: str, default: float = 0.0) -> float:
        answer = self.answer(key) or {}
        raw = answer.get("confidence")
        if raw is None:
            return float(default)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return float(default)


def is_decision_model_enabled() -> bool:
    """True only when not forced mock and an OpenGateway key is available."""
    return bool(getattr(settings, "decision_model_enabled", False))


def reset_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def reset_stats() -> None:
    with _LOCK:
        for key in _STATS:
            _STATS[key] = 0 if isinstance(_STATS[key], int) else ""
        _STATS["last_model"] = ""
        _STATS["last_error"] = ""


def stats() -> dict[str, Any]:
    """Small process-local counter snapshot for diagnostics."""
    with _LOCK:
        return dict(_STATS)


def _cache_key(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> dict[str, Any] | None:
    now = time.monotonic()
    with _LOCK:
        entry = _CACHE.get(key)
        if not entry:
            return None
        expires_at, value = entry
        if expires_at <= now:
            _CACHE.pop(key, None)
            return None
        _STATS["cache_hits"] = int(_STATS.get("cache_hits") or 0) + 1
        return value


def _cache_put(key: str, value: dict[str, Any]) -> None:
    expires_at = time.monotonic() + _CACHE_TTL_SECONDS
    with _LOCK:
        if len(_CACHE) >= _CACHE_MAX_ENTRIES:
            oldest = min(_CACHE, key=lambda item: _CACHE[item][0])
            _CACHE.pop(oldest, None)
        _CACHE[key] = (expires_at, value)


def _record_error(message: str) -> None:
    with _LOCK:
        _STATS["errors"] = int(_STATS.get("errors") or 0) + 1
        _STATS["last_error"] = str(message or "")[:240]


def decide(
    state: Any,
    questions: dict[str, dict[str, Any]],
    *,
    model: str | None = None,
    timeout: float | None = None,
    use_cache: bool = True,
) -> DecisionResult | None:
    """Call OpenGateway Decisions and return typed answers, or ``None`` on failure."""
    if not is_decision_model_enabled():
        return None
    if not isinstance(questions, dict) or not (1 <= len(questions) <= 64):
        return None
    if state is None or not isinstance(state, (str, dict, list)):
        return None
    model_name = str(model or getattr(settings, "DECISION_MODEL", "") or "sionic-ai/jev-omni")
    payload: dict[str, Any] = {
        "model": model_name,
        "state": state,
        "questions": questions,
    }
    fallback = str(getattr(settings, "DECISION_FALLBACK_MODEL", "") or "").strip()
    if fallback:
        payload["extra"] = {"fallbacks": [fallback]}
    cache_key = _cache_key(payload) if use_cache else ""
    if cache_key:
        cached = _cache_get(cache_key)
        if cached is not None:
            return DecisionResult(
                model=str(cached.get("model") or model_name),
                answers=dict(cached.get("answers") or {}),
                usage=dict(cached.get("usage") or {}),
                latency_ms=0,
                cached=True,
            )

    base_url = str(getattr(settings, "DECISION_BASE_URL", "") or "").rstrip("/")
    if not base_url:
        _record_error("missing_base_url")
        return None
    url = f"{base_url}/decisions"
    api_key = str(getattr(settings, "DECISION_API_KEY", "") or "").strip()
    effective_timeout = float(
        timeout if timeout is not None else getattr(settings, "DECISION_TIMEOUT_SECONDS", 4.0)
    )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    started = time.perf_counter()
    with _LOCK:
        _STATS["calls"] = int(_STATS.get("calls") or 0) + 1
    try:
        response = httpx.post(
            url,
            headers=headers,
            json=payload,
            timeout=httpx.Timeout(effective_timeout, connect=min(2.0, effective_timeout)),
        )
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        if response.status_code < 200 or response.status_code >= 300:
            _record_error(f"http_{response.status_code}:{response.text[:160]}")
            LOGGER.warning("decisions call failed: HTTP %s", response.status_code)
            return None
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
            _record_error("malformed_response")
            return None
        answers = {
            str(key): value
            for key, value in data["answers"].items()
            if isinstance(value, dict)
        }
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        result_model = str(data.get("model") or model_name)
        with _LOCK:
            _STATS["successes"] = int(_STATS.get("successes") or 0) + 1
            _STATS["input_tokens"] = int(_STATS.get("input_tokens") or 0) + int(
                usage.get("input_tokens") or 0
            )
            _STATS["last_latency_ms"] = latency_ms
            _STATS["last_model"] = result_model
            _STATS["last_error"] = ""
        if cache_key:
            _cache_put(
                cache_key,
                {
                    "model": result_model,
                    "answers": answers,
                    "usage": usage,
                },
            )
        return DecisionResult(
            model=result_model,
            answers=answers,
            usage=usage,
            latency_ms=latency_ms,
        )
    except httpx.TimeoutException:
        _record_error("timeout")
        LOGGER.warning("decisions call timed out after %.1fs", effective_timeout)
        return None
    except Exception as exc:  # noqa: BLE001 - fail-open by design
        _record_error(f"{type(exc).__name__}:{exc}")
        LOGGER.warning("decisions call failed: %s", type(exc).__name__)
        return None


def health() -> dict[str, Any]:
    """Diagnostic summary for /api/health/ready."""
    return {
        "enabled": is_decision_model_enabled(),
        "model": str(getattr(settings, "DECISION_MODEL", "") or ""),
        "fallback_model": str(getattr(settings, "DECISION_FALLBACK_MODEL", "") or ""),
        "stats": stats(),
    }
