"""Agent pack platform API: manifests, toggles, dispatch, and alert inbox."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from backend import db, hooks_store
from backend.agent_core import packs

router = APIRouter()


@router.get("/api/agent-packs")
def api_agent_packs_list() -> dict[str, Any]:
    return {"ok": True, "packs": packs.list_packs()}


@router.patch("/api/agent-packs/{pack_id}")
async def api_agent_packs_toggle(pack_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    if "enabled" not in body:
        raise HTTPException(status_code=400, detail="enabled 필드가 필요합니다.")
    try:
        pack = packs.set_pack_enabled(pack_id, bool(body["enabled"]))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="알 수 없는 에이전트 팩입니다.") from exc
    return {"ok": True, "pack": pack, "packs": packs.list_packs()}


@router.post("/api/agent-packs/{pack_id}/dispatch")
async def api_agent_packs_dispatch(pack_id: str, request: Request) -> dict[str, Any]:
    pack = packs.get_pack(pack_id)
    if pack is None:
        raise HTTPException(status_code=404, detail="알 수 없는 에이전트 팩입니다.")
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON 객체 본문이 필요합니다.")
    payload = body.get("payload")
    if not isinstance(payload, dict):
        payload = {
            key: value
            for key, value in body.items()
            if key not in {"event_type", "source", "dedupe_key", "sync"}
        }
    event_type = str(body.get("event_type") or "").strip()
    if not event_type:
        if pack.event_prefixes:
            event_type = pack.event_prefixes[0] + "event"
        else:
            raise HTTPException(status_code=400, detail="event_type이 필요합니다.")
    event = hooks_store.enqueue_hook_event(
        event_type=event_type,
        payload=payload,
        source=str(body.get("source") or f"pack:{pack_id}"),
        dedupe_key=str(body.get("dedupe_key") or ""),
    )
    duplicate = bool(event.get("duplicate"))
    result = None
    if bool(body.get("sync", True)) and not duplicate:
        from backend.main import _process_hooks_now

        result = _process_hooks_now()
        refreshed = next(
            (
                item
                for item in hooks_store.list_hook_events(limit=200)
                if item.get("id") == event.get("id")
            ),
            None,
        )
        if refreshed is not None:
            event = refreshed
    event = {**event, "duplicate": duplicate}
    return {
        "ok": True,
        "pack": packs.manifest(pack),
        "event": event,
        "result": result,
        "alerts": db.get_agent_alerts(limit=10),
    }


@router.get("/api/agent-alerts")
def api_agent_alerts(
    since: str = Query(default=""),
    include_acknowledged: bool = Query(default=False),
    limit: int = Query(default=30, ge=1, le=100),
) -> dict[str, Any]:
    alerts = db.get_agent_alerts(
        since=since,
        limit=limit,
        include_acknowledged=include_acknowledged,
    )
    return {"ok": True, "alerts": alerts}


@router.post("/api/agent-alerts/{alert_id}/ack")
def api_agent_alert_ack(alert_id: str) -> dict[str, Any]:
    alert = db.acknowledge_agent_alert(alert_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="알림을 찾을 수 없습니다.")
    return {"ok": True, "alert": alert}
