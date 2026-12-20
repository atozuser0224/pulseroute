"""Team collaboration: invite codes, shared availability, shared event proposals.

Team metadata lives in the shared auth database so multiple users can
coordinate; availability only exposes busy/free intervals (never private event
titles). Confirmed proposals are written to each member's own user database.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import date as date_cls
from datetime import datetime, timedelta
from typing import Any

from backend import db, routing

_SLOT_START_DEFAULT = 10
_SLOT_END_DEFAULT = 22


class TeamConflictError(Exception):
    def __init__(self, conflicts: list[dict[str, Any]]) -> None:
        super().__init__("team members have conflicts")
        self.conflicts = conflicts


def _now() -> str:
    return db.now_iso()


def _user_brief(user_id: str) -> dict[str, Any]:
    with db.get_auth_conn() as conn:
        row = conn.execute(
            "SELECT id, username, display_name FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    if row is None:
        return {"user_id": user_id, "display_name": "멤버"}
    return {
        "user_id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"] or row["username"],
    }


def _row_to_team(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "invite_code": row["invite_code"],
        "owner_id": row["owner_id"],
        "created_at": row["created_at"],
    }


def _row_to_proposal(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "team_id": row["team_id"],
        "created_by": row["created_by"],
        "title": row["title"],
        "date": row["date"],
        "start_time": row["start_time"],
        "end_time": row["end_time"],
        "location_name": row["location_name"],
        "status": row["status"],
        "created_at": row["created_at"],
        "confirmed_at": row["confirmed_at"],
    }


def _team_members(team_id: str) -> list[dict[str, Any]]:
    with db.get_auth_conn() as conn:
        rows = conn.execute(
            """
            SELECT m.user_id, m.display_name, m.joined_at
            FROM team_members m WHERE m.team_id = ? ORDER BY m.joined_at ASC
            """,
            (team_id,),
        ).fetchall()
    return [
        {
            "user_id": row["user_id"],
            "display_name": row["display_name"] or row["user_id"],
            "joined_at": row["joined_at"],
        }
        for row in rows
    ]


def _require_member(team_id: str, user_id: str) -> dict[str, Any]:
    with db.get_auth_conn() as conn:
        team = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
        member = conn.execute(
            "SELECT 1 FROM team_members WHERE team_id = ? AND user_id = ?",
            (team_id, user_id),
        ).fetchone()
    if team is None:
        raise LookupError("team not found")
    if member is None:
        raise PermissionError("not a team member")
    return _row_to_team(team)


def _team_detail(team: dict[str, Any], user_id: str) -> dict[str, Any]:
    members = _team_members(team["id"])
    with db.get_auth_conn() as conn:
        proposals = conn.execute(
            "SELECT * FROM team_proposals WHERE team_id = ? ORDER BY date ASC, start_time ASC",
            (team["id"],),
        ).fetchall()
    return {
        **team,
        "role": "owner" if team["owner_id"] == user_id else "member",
        "members": members,
        "member_count": len(members),
        "proposals": [_row_to_proposal(row) for row in proposals],
    }


def create_team(name: str, user: dict[str, Any]) -> dict[str, Any]:
    clean = str(name or "").strip()
    if not clean:
        raise ValueError("팀 이름이 필요합니다.")
    uid = str(user["id"])
    display_name = str(user.get("display_name") or user.get("username") or "멤버")
    team_id = f"team_{uuid.uuid4().hex[:10]}"
    invite_code = secrets.token_urlsafe(6).replace("-", "").replace("_", "").upper()[:8]
    now = _now()
    with db.get_auth_conn() as conn:
        conn.execute(
            "INSERT INTO teams (id, name, invite_code, owner_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (team_id, clean[:60], invite_code, uid, now),
        )
        conn.execute(
            "INSERT INTO team_members (team_id, user_id, display_name, joined_at) VALUES (?, ?, ?, ?)",
            (team_id, uid, display_name[:60], now),
        )
    return _team_detail(
        {
            "id": team_id,
            "name": clean[:60],
            "invite_code": invite_code,
            "owner_id": uid,
            "created_at": now,
        },
        uid,
    )


def join_team(code: str, user: dict[str, Any]) -> dict[str, Any]:
    clean = str(code or "").strip().upper()
    if not clean:
        raise LookupError("invite code required")
    uid = str(user["id"])
    display_name = str(user.get("display_name") or user.get("username") or "멤버")
    with db.get_auth_conn() as conn:
        team = conn.execute(
            "SELECT * FROM teams WHERE invite_code = ?", (clean,)
        ).fetchone()
        if team is None:
            raise LookupError("invalid invite code")
        conn.execute(
            """
            INSERT OR IGNORE INTO team_members (team_id, user_id, display_name, joined_at)
            VALUES (?, ?, ?, ?)
            """,
            (team["id"], uid, display_name[:60], _now()),
        )
    return _team_detail(_row_to_team(team), uid)


def list_teams(user_id: str) -> list[dict[str, Any]]:
    with db.get_auth_conn() as conn:
        rows = conn.execute(
            """
            SELECT t.* FROM teams t
            JOIN team_members m ON m.team_id = t.id
            WHERE m.user_id = ? ORDER BY t.created_at ASC
            """,
            (user_id,),
        ).fetchall()
    teams: list[dict[str, Any]] = []
    for row in rows:
        team = _row_to_team(row)
        teams.append(
            {
                **team,
                "role": "owner" if team["owner_id"] == user_id else "member",
                "member_count": len(_team_members(team["id"])),
            }
        )
    return teams


def get_team(team_id: str, user_id: str) -> dict[str, Any]:
    team = _require_member(team_id, user_id)
    return _team_detail(team, user_id)


def leave_team(team_id: str, user_id: str) -> dict[str, Any]:
    team = _require_member(team_id, user_id)
    with db.get_auth_conn() as conn:
        conn.execute(
            "DELETE FROM team_members WHERE team_id = ? AND user_id = ?",
            (team_id, user_id),
        )
        remaining = conn.execute(
            "SELECT user_id FROM team_members WHERE team_id = ? ORDER BY joined_at ASC LIMIT 1",
            (team_id,),
        ).fetchone()
        if remaining is None:
            conn.execute("DELETE FROM team_proposals WHERE team_id = ?", (team_id,))
            conn.execute("DELETE FROM teams WHERE id = ?", (team_id,))
            return {"ok": True, "deleted": True, "team_id": team_id}
        if team["owner_id"] == user_id:
            conn.execute(
                "UPDATE teams SET owner_id = ? WHERE id = ?",
                (remaining["user_id"], team_id),
            )
    return {"ok": True, "deleted": False, "team_id": team_id}


def _parse_hm(value: str) -> int:
    parts = str(value or "").strip().split(":")
    if len(parts) < 2:
        raise ValueError("시간은 HH:MM 형식이어야 합니다.")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 24 and 0 <= minute < 60):
        raise ValueError("시간 범위가 잘못되었습니다.")
    return hour * 60 + minute


def _busy_intervals(user_id: str, day: str) -> list[tuple[int, int]]:
    token = db.set_current_user_id(user_id)
    try:
        blocks = db.get_schedule(date=day)
    finally:
        db.reset_current_user_id(token)
    intervals: list[tuple[int, int]] = []
    for block in blocks:
        if block.get("flexibility") == "TRAVEL":
            continue
        if str(block.get("status") or "").upper() == "CANCELED":
            continue
        try:
            start = datetime.fromisoformat(str(block.get("start_time"))[:19])
            end = datetime.fromisoformat(str(block.get("end_time"))[:19])
        except ValueError:
            continue
        start_min = start.hour * 60 + start.minute
        end_min = end.hour * 60 + end.minute
        if end_min <= start_min:
            end_min = start_min + 1
        intervals.append((start_min, end_min))
    return intervals


def _date_list(date_from: str, date_to: str) -> list[str]:
    try:
        start = date_cls.fromisoformat(date_from)
        end = date_cls.fromisoformat(date_to)
    except ValueError as exc:
        raise ValueError("날짜는 YYYY-MM-DD 형식이어야 합니다.") from exc
    if end < start:
        raise ValueError("date_to는 date_from 이후여야 합니다.")
    if (end - start).days > 14:
        raise ValueError("조회 기간은 최대 14일입니다.")
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]


def team_availability(
    team_id: str,
    user_id: str,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    start_hour: int = _SLOT_START_DEFAULT,
    end_hour: int = _SLOT_END_DEFAULT,
    slot_minutes: int = 60,
) -> dict[str, Any]:
    """Busy/free grid + common free slots for every member (no event titles)."""
    _require_member(team_id, user_id)
    members = _team_members(team_id)
    today = db.today_str()
    start_day = date_from or today
    end_day = date_to or (date_cls.fromisoformat(start_day) + timedelta(days=6)).isoformat()
    if not (0 <= start_hour < end_hour <= 24):
        raise ValueError("시간 범위가 잘못되었습니다.")
    if slot_minutes not in (30, 60):
        raise ValueError("slot_minutes는 30 또는 60만 지원합니다.")
    days = _date_list(start_day, end_day)
    slot_span = max(1, slot_minutes)

    result_days: dict[str, Any] = {}
    for day in days:
        busy_by_member: dict[str, list[tuple[int, int]]] = {
            member["user_id"]: _busy_intervals(member["user_id"], day)
            for member in members
        }
        slots: list[dict[str, Any]] = []
        free_minutes: list[tuple[int, int]] = []
        cursor = start_hour * 60
        end_limit = end_hour * 60
        while cursor + slot_span <= end_limit:
            slot_end = cursor + slot_span
            busy_members = [
                member["display_name"]
                for member in members
                if any(
                    busy_start < slot_end and busy_end > cursor
                    for busy_start, busy_end in busy_by_member[member["user_id"]]
                )
            ]
            label = f"{cursor // 60:02d}:{cursor % 60:02d}"
            slots.append(
                {
                    "start": label,
                    "end": f"{slot_end // 60:02d}:{slot_end % 60:02d}",
                    "free": not busy_members,
                    "busy_members": busy_members,
                }
            )
            if not busy_members:
                if free_minutes and free_minutes[-1][1] == cursor:
                    free_minutes[-1] = (free_minutes[-1][0], slot_end)
                else:
                    free_minutes.append((cursor, slot_end))
            cursor = slot_end
        result_days[day] = {
            "slots": slots,
            "common_slots": [
                {
                    "start": f"{begin // 60:02d}:{begin % 60:02d}",
                    "end": f"{finish // 60:02d}:{finish % 60:02d}",
                }
                for begin, finish in free_minutes
            ],
        }
    return {
        "ok": True,
        "team_id": team_id,
        "date_from": start_day,
        "date_to": end_day,
        "slot_minutes": slot_minutes,
        "members": [{"user_id": m["user_id"], "display_name": m["display_name"]} for m in members],
        "days": result_days,
    }


def _normalize_window(date_str: str, start: str, end: str) -> tuple[str, str, str, str]:
    try:
        day = date_cls.fromisoformat(date_str).isoformat()
    except ValueError as exc:
        raise ValueError("날짜는 YYYY-MM-DD 형식이어야 합니다.") from exc
    start_min = _parse_hm(start)
    end_min = _parse_hm(end)
    if end_min <= start_min:
        raise ValueError("종료 시각은 시작 시각 이후여야 합니다.")
    start_hm = f"{start_min // 60:02d}:{start_min % 60:02d}"
    end_hm = f"{end_min // 60:02d}:{end_min % 60:02d}"
    return day, start_hm, end_hm, f"{day}T{start_hm}"


def _window_conflicts(
    team_id: str, day: str, start_min: int, end_min: int
) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    for member in _team_members(team_id):
        if any(
            busy_start < end_min and busy_end > start_min
            for busy_start, busy_end in _busy_intervals(member["user_id"], day)
        ):
            conflicts.append(
                {
                    "user_id": member["user_id"],
                    "display_name": member["display_name"],
                }
            )
    return conflicts


def propose_team_event(
    team_id: str,
    user_id: str,
    *,
    title: str,
    date: str,
    start_time: str,
    end_time: str,
    location_name: str = "",
) -> dict[str, Any]:
    team = _require_member(team_id, user_id)
    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("약속 제목이 필요합니다.")
    day, start_hm, end_hm, _ = _normalize_window(date, start_time, end_time)
    conflicts = _window_conflicts(team_id, day, _parse_hm(start_hm), _parse_hm(end_hm))
    proposal_id = f"tp_{uuid.uuid4().hex[:10]}"
    created = _now()
    with db.get_auth_conn() as conn:
        conn.execute(
            """
            INSERT INTO team_proposals (
                id, team_id, created_by, title, date, start_time, end_time,
                location_name, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PROPOSED', ?)
            """,
            (
                proposal_id,
                team_id,
                user_id,
                clean_title[:120],
                day,
                start_hm,
                end_hm,
                str(location_name or "").strip()[:120],
                created,
            ),
        )
    return {
        "ok": True,
        "proposal": {
            "id": proposal_id,
            "team_id": team_id,
            "created_by": user_id,
            "title": clean_title[:120],
            "date": day,
            "start_time": start_hm,
            "end_time": end_hm,
            "location_name": str(location_name or "").strip()[:120],
            "status": "PROPOSED",
            "created_at": created,
            "confirmed_at": "",
        },
        "conflicts": conflicts,
        "team_name": team["name"],
    }


def confirm_team_proposal(
    team_id: str,
    proposal_id: str,
    user_id: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    team = _require_member(team_id, user_id)
    with db.get_auth_conn() as conn:
        row = conn.execute(
            "SELECT * FROM team_proposals WHERE id = ? AND team_id = ?",
            (proposal_id, team_id),
        ).fetchone()
    if row is None:
        raise LookupError("proposal not found")
    proposal = _row_to_proposal(row)
    if proposal["status"] != "PROPOSED":
        raise ValueError("이미 처리된 제안입니다.")
    conflicts = _window_conflicts(
        team_id,
        proposal["date"],
        _parse_hm(proposal["start_time"]),
        _parse_hm(proposal["end_time"]),
    )
    if conflicts and not force:
        raise TeamConflictError(conflicts)

    location = proposal["location_name"] or proposal["title"]
    try:
        lat, lng = routing.resolve_coord(proposal["location_name"]) if proposal["location_name"] else (0.0, 0.0)
    except Exception:
        lat, lng = 0.0, 0.0
    members = _team_members(team_id)
    created_blocks: list[dict[str, Any]] = []
    for member in members:
        token = db.set_current_user_id(member["user_id"])
        try:
            existing = [
                b
                for b in db.get_schedule(date=proposal["date"])
                if b.get("related_room") == f"TEAM:{team_id}"
                and b.get("start_time") == f"{proposal['date']}T{proposal['start_time']}:00"
                and b.get("title") == proposal["title"]
            ]
            if existing:
                block = existing[0]
            else:
                block = db.create_schedule_block(
                    {
                        "date": proposal["date"],
                        "title": proposal["title"],
                        "start_time": f"{proposal['date']}T{proposal['start_time']}:00",
                        "end_time": f"{proposal['date']}T{proposal['end_time']}:00",
                        "flexibility": "HARD",
                        "location_name": location,
                        "lat": float(lat),
                        "lng": float(lng),
                        "status": "CONFIRMED",
                        "related_room": f"TEAM:{team_id}",
                    }
                )
                db.save_chat_message(
                    role="system_event",
                    content=f"팀 일정 확정 · {proposal['title']} ({proposal['date']} {proposal['start_time']}~{proposal['end_time']})",
                    attached_decision_id=None,
                )
            db.save_agent_alert(
                kind="TEAM_UPDATE",
                title=f"{team['name']} 일정 확정",
                body=(
                    f"{proposal['title']} · {proposal['date']} "
                    f"{proposal['start_time']}~{proposal['end_time']} ({location})"
                ),
                dedupe_key=f"team:{proposal_id}:{member['user_id']}",
                meta={"team_id": team_id, "proposal_id": proposal_id},
            )
            created_blocks.append(
                {"user_id": member["user_id"], "block_id": block["id"]}
            )
        finally:
            db.reset_current_user_id(token)

    confirmed_at = _now()
    with db.get_auth_conn() as conn:
        conn.execute(
            "UPDATE team_proposals SET status = 'CONFIRMED', confirmed_at = ? WHERE id = ?",
            (confirmed_at, proposal_id),
        )
    proposal["status"] = "CONFIRMED"
    proposal["confirmed_at"] = confirmed_at
    return {
        "ok": True,
        "proposal": proposal,
        "conflicts_overridden": conflicts,
        "blocks": created_blocks,
    }
