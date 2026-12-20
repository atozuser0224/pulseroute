"""Calendar sync API: ICS import and export."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from backend import calendar_sync

router = APIRouter()


async def _load_ics_from_request(body: dict[str, Any]) -> tuple[str, str]:
    ics_text = str(body.get("ics_text") or "").strip()
    ics_url = str(body.get("ics_url") or "").strip()
    if ics_text:
        return ics_text, ""
    if not ics_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="ics_text 또는 http(s) ics_url이 필요합니다.")
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            response = await client.get(ics_url)
            response.raise_for_status()
            return response.text, ics_url
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"ICS 가져오기 실패: {exc}") from exc


@router.post("/api/calendar/import")
async def api_calendar_import(request: Request) -> dict[str, Any]:
    body = await request.json()
    ics_text, ics_url = await _load_ics_from_request(body)
    source = str(body.get("source") or body.get("calendar") or "ics")
    result = calendar_sync.import_ics(ics_text, source=source)
    from backend.main import get_app_state

    state = get_app_state()
    return {**result, "ics_url": ics_url, "state": state}


@router.get("/api/calendar/export.ics")
def api_calendar_export() -> Response:
    content = calendar_sync.export_ics()
    return Response(
        content=content,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="haru-schedule.ics"'},
    )
