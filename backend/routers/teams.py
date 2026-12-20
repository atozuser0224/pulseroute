"""Team collaboration API: teams, availability, and shared-event proposals."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from backend import db, teams

router = APIRouter()


def _current_user() -> dict[str, Any]:
    uid = db.get_current_user_id()
    if not uid:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    info = teams._user_brief(uid)
    return {"id": uid, **info}


@router.get("/api/teams")
def api_teams_list() -> dict[str, Any]:
    user = _current_user()
    return {"ok": True, "teams": teams.list_teams(user["id"])}


@router.post("/api/teams")
async def api_teams_create(request: Request) -> dict[str, Any]:
    user = _current_user()
    body = await request.json()
    try:
        team = teams.create_team(str(body.get("name") or ""), user)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "team": team}


@router.post("/api/teams/join")
async def api_teams_join(request: Request) -> dict[str, Any]:
    user = _current_user()
    body = await request.json()
    try:
        team = teams.join_team(str(body.get("code") or ""), user)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "team": team}


@router.get("/api/teams/{team_id}")
def api_team_detail(team_id: str) -> dict[str, Any]:
    user = _current_user()
    try:
        team = teams.get_team(team_id, user["id"])
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"ok": True, "team": team}


@router.post("/api/teams/{team_id}/leave")
def api_team_leave(team_id: str) -> dict[str, Any]:
    user = _current_user()
    try:
        result = teams.leave_team(team_id, user["id"])
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return result


@router.get("/api/teams/{team_id}/availability")
def api_team_availability(
    team_id: str,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    start_hour: int = Query(default=10, ge=0, le=23),
    end_hour: int = Query(default=22, ge=1, le=24),
    slot_minutes: int = Query(default=60),
) -> dict[str, Any]:
    user = _current_user()
    try:
        return teams.team_availability(
            team_id,
            user["id"],
            date_from=date_from,
            date_to=date_to,
            start_hour=start_hour,
            end_hour=end_hour,
            slot_minutes=slot_minutes,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/teams/{team_id}/propose")
async def api_team_propose(team_id: str, request: Request) -> dict[str, Any]:
    user = _current_user()
    body = await request.json()
    try:
        return teams.propose_team_event(
            team_id,
            user["id"],
            title=str(body.get("title") or ""),
            date=str(body.get("date") or db.today_str()),
            start_time=str(body.get("start_time") or ""),
            end_time=str(body.get("end_time") or ""),
            location_name=str(body.get("location_name") or ""),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/teams/{team_id}/proposals/{proposal_id}/confirm")
async def api_team_confirm(team_id: str, proposal_id: str, request: Request) -> dict[str, Any]:
    user = _current_user()
    try:
        body = await request.json()
    except Exception:
        body = {}
    force = bool(body.get("force", False)) if isinstance(body, dict) else False
    try:
        return teams.confirm_team_proposal(team_id, proposal_id, user["id"], force=force)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except teams.TeamConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"message": "일정 충돌이 있는 멤버가 있습니다.", "conflicts": exc.conflicts},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
