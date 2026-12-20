"""Push delivery API: token registration, status, and test sends."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from backend import db, push
from backend.config import settings

router = APIRouter()


def _mask(token: str) -> str:
    value = str(token or "")
    if len(value) <= 8:
        return value[:2] + "…"
    return value[:4] + "…" + value[-4:]


@router.post("/api/push/register")
async def api_push_register(request: Request) -> dict[str, Any]:
    body = await request.json()
    token = str(body.get("token") or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="token이 필요합니다.")
    try:
        record = db.upsert_push_token(
            token,
            platform=str(body.get("platform") or "web"),
            endpoint=str(body.get("endpoint") or ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "token": {
            "id": record["id"],
            "token": _mask(record["token"]),
            "platform": record["platform"],
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
        },
    }


@router.delete("/api/push/register")
def api_push_unregister(token: str = Query(default="")) -> dict[str, Any]:
    removed = db.delete_push_token(token)
    return {"ok": True, "removed": removed}


@router.get("/api/push/status")
def api_push_status() -> dict[str, Any]:
    tokens = db.get_push_tokens()
    return {
        "ok": True,
        "relay_configured": bool(settings.PUSH_WEBHOOK_URL.strip()),
        "tokens": [
            {
                "id": token["id"],
                "token": _mask(token["token"]),
                "platform": token["platform"],
                "created_at": token["created_at"],
                "updated_at": token["updated_at"],
            }
            for token in tokens
        ],
    }


@router.delete("/api/push/register/{token_id}")
def api_push_unregister_by_id(token_id: str) -> dict[str, Any]:
    removed = db.delete_push_token_by_id(token_id)
    if not removed:
        raise HTTPException(status_code=404, detail="등록된 토큰을 찾을 수 없습니다.")
    return {"ok": True, "removed": True}


@router.post("/api/push/test")
async def api_push_test(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    title = str((body or {}).get("title") or "하루 테스트 알림")
    message = str((body or {}).get("body") or "푸시 릴레이 연결을 확인했어요.")
    return push.send_push_alert({"title": title, "body": message, "kind": "TEST"})
