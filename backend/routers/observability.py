"""Observability API: per-user agent metrics."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backend import observability

router = APIRouter()


@router.get("/api/metrics")
def api_metrics() -> dict[str, Any]:
    return {"ok": True, "metrics": observability.build_metrics()}
