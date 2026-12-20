"""Two-way iCalendar (.ics) sync: parse/import external feeds and export schedule."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from backend import db, routing

_KST_OFFSET = timedelta(hours=9)


def _unfold(text: str) -> list[str]:
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    unfolded = re.sub(r"\n[ \t]", "", normalized)
    return [line for line in unfolded.split("\n") if line.strip()]


def _parse_property(line: str) -> tuple[str, dict[str, str], str]:
    if ":" not in line:
        return "", {}, ""
    head, value = line.split(":", 1)
    parts = head.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            k, v = part.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value.strip()


def _unescape(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _escape(value: str) -> str:
    return (
        str(value or "")
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _parse_duration(value: str) -> timedelta | None:
    match = re.fullmatch(
        r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?",
        str(value or "").strip().upper(),
    )
    if not match:
        return None
    weeks, days, hours, minutes, seconds = (int(x or 0) for x in match.groups())
    return timedelta(
        weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds
    )


def _parse_ics_datetime(
    value: str, params: dict[str, str]
) -> tuple[datetime | None, bool]:
    """Return (local naive datetime, all_day). UTC 'Z' values convert to KST."""
    raw = str(value or "").strip()
    is_date_only = params.get("VALUE", "").upper() == "DATE" or bool(
        re.fullmatch(r"\d{8}", raw)
    )
    if is_date_only and re.fullmatch(r"\d{8}", raw):
        return datetime.strptime(raw, "%Y%m%d"), True
    match = re.fullmatch(r"(\d{8})T(\d{6})(Z?)", raw)
    if not match:
        return None, False
    parsed = datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
    if match.group(3) == "Z":
        parsed += _KST_OFFSET
    return parsed, False


def _fmt(dt: datetime, all_day: bool) -> str:
    if all_day:
        return dt.strftime("%Y-%m-%dT00:00:00")
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def parse_ics(
    ics_text: str, *, today: str | None = None
) -> list[dict[str, Any]]:
    """Parse VEVENT blocks into schedule-block dictionaries, skipping past events."""
    today_str = today or db.today_str()
    events: list[dict[str, Any]] = []
    for match in re.finditer(r"BEGIN:VEVENT([\s\S]*?)END:VEVENT", str(ics_text or "")):
        props: dict[str, tuple[dict[str, str], str]] = {}
        for line in _unfold(match.group(1)):
            name, params, value = _parse_property(line)
            if name and name not in props:
                props[name] = (params, value)
        if "DTSTART" not in props:
            continue
        start_params, start_val = props["DTSTART"]
        start_dt, all_day = _parse_ics_datetime(start_val, start_params)
        if start_dt is None:
            continue
        end_dt: datetime | None = None
        if "DTEND" in props:
            end_params, end_val = props["DTEND"]
            end_dt, _ = _parse_ics_datetime(end_val, end_params)
        if end_dt is None and "DURATION" in props:
            delta = _parse_duration(props["DURATION"][1])
            if delta is not None:
                end_dt = start_dt + delta
        if end_dt is None:
            end_dt = start_dt + (timedelta(days=1) if all_day else timedelta(hours=1))
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(hours=1)

        date_str = start_dt.strftime("%Y-%m-%d")
        if date_str < today_str or end_dt.strftime("%Y-%m-%d") < today_str:
            continue
        if all_day:
            start_iso = _fmt(start_dt, True)
            end_iso = f"{end_dt.strftime('%Y-%m-%d')}T23:59:00"
        else:
            start_iso = _fmt(start_dt, False)
            end_iso = _fmt(end_dt, False)

        summary = _unescape(props.get("SUMMARY", ({}, ""))[1]).strip() or "캘린더 일정"
        location = _unescape(props.get("LOCATION", ({}, ""))[1]).strip()
        uid = props.get("UID", ({}, ""))[1].strip()
        if not uid:
            uid = f"{date_str}:{start_iso[11:]}:{summary}"
        events.append(
            {
                "uid": uid[:200],
                "summary": summary[:200],
                "location": location[:200],
                "date": date_str,
                "start_time": start_iso,
                "end_time": end_iso,
                "all_day": all_day,
            }
        )
    return events


def import_ics(
    ics_text: str,
    *,
    source: str = "ics",
    now: datetime | None = None,
    resolve_coord: Callable[[str], tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """Upsert parsed events by UID and delete mapped blocks removed from the feed."""
    current = now or datetime.now()
    events = parse_ics(ics_text, today=current.strftime("%Y-%m-%d"))
    source_key = str(source or "ics")[:60]
    all_maps = db.get_device_state("ics_sync_map")
    maps: dict[str, Any] = all_maps if isinstance(all_maps, dict) else {}
    raw_map = maps.get(source_key)
    source_map: dict[str, str] = (
        {str(k): str(v) for k, v in raw_map.items()}
        if isinstance(raw_map, dict)
        else {}
    )
    existing = {block["id"]: block for block in db.get_schedule()}
    coord_fn = resolve_coord or routing.resolve_coord

    created = updated = deleted = skipped = 0
    seen: set[str] = set()
    for event in events:
        uid = event["uid"]
        seen.add(uid)
        location = event["location"]
        try:
            lat, lng = coord_fn(location) if location else (0.0, 0.0)
        except Exception:
            lat, lng = 0.0, 0.0
        block_id = source_map.get(uid)
        current_block = existing.get(block_id) if block_id else None
        desired = {
            "date": event["date"],
            "title": event["summary"],
            "start_time": event["start_time"],
            "end_time": event["end_time"],
            "flexibility": (current_block or {}).get("flexibility") or "HARD",
            "location_name": location or event["summary"],
            "lat": float(lat),
            "lng": float(lng),
            "status": "CONFIRMED",
            "related_room": f"ICS:{source_key}",
        }
        if block_id and current_block is not None:
            changed = any(
                current_block.get(field) != value
                for field, value in desired.items()
                if field in {"date", "title", "start_time", "end_time", "location_name"}
            )
            if changed:
                db.update_schedule_block(block_id, desired)
                updated += 1
            else:
                skipped += 1
            continue
        if block_id:
            source_map.pop(uid, None)
        created_block = db.create_schedule_block(desired)
        source_map[uid] = created_block["id"]
        existing[created_block["id"]] = created_block
        created += 1

    for uid, block_id in list(source_map.items()):
        if uid in seen:
            continue
        block = existing.get(block_id)
        if block is not None and str(block.get("related_room") or "").startswith("ICS:"):
            db.delete_schedule_block(block_id)
            deleted += 1
        source_map.pop(uid, None)

    maps[source_key] = source_map
    db.set_device_state("ics_sync_map", maps)
    return {
        "ok": True,
        "source": source_key,
        "total": len(events),
        "created": created,
        "updated": updated,
        "deleted": deleted,
        "skipped": skipped,
        "synced_count": created + updated,
    }


def export_ics(blocks: list[dict[str, Any]] | None = None, calendar_name: str = "하루") -> str:
    """Serialize non-cancelled schedule blocks as an RFC 5545 VCALENDAR."""
    items = blocks if blocks is not None else db.get_schedule()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//PulseRoute//Haru//KO",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{_escape(calendar_name)}",
    ]
    for block in items:
        if str(block.get("status") or "").upper() == "CANCELED":
            continue
        start = str(block.get("start_time") or "").replace("-", "").replace(":", "")
        end = str(block.get("end_time") or "").replace("-", "").replace(":", "")
        if len(start) < 15 or len(end) < 15:
            continue
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{_escape(str(block.get('id') or ''))}@pulseroute",
                f"DTSTAMP:{stamp}",
                f"DTSTART;TZID=Asia/Seoul:{start[:15]}",
                f"DTEND;TZID=Asia/Seoul:{end[:15]}",
                f"SUMMARY:{_escape(str(block.get('title') or ''))}",
                f"LOCATION:{_escape(str(block.get('location_name') or ''))}",
                f"DESCRIPTION:{_escape('하루 · ' + str(block.get('flexibility') or ''))}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
