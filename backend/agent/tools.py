"""LangChain @tool definitions for the PulseRoute Deep Agent."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool

from backend import db, people_graph, room_memory, routing, scheduler


@tool
def get_current_schedule(date: str = "") -> dict[str, Any]:
    """Fetch current schedule blocks for a date (YYYY-MM-DD) from SQLite.

    Leave `date` empty to use the user's current local date.
    """
    resolved = date or db.today_str()
    blocks = db.get_schedule(date=resolved)
    return {"date": resolved, "count": len(blocks), "blocks": blocks}


@tool
def get_user_profile() -> dict[str, Any]:
    """Fetch the active user personalization profile (transport, buffer, tone)."""
    profile = db.get_active_profile()
    return profile or {}


@tool
def get_conversation_history(
    room_title: str = "",
    limit: int = 10,
    query: str = "",
) -> dict[str, Any]:
    """Fetch recent notification, Pi chat history, and per-room relationship/RAG context."""
    bounded = max(1, min(int(limit), 50))
    notifications = db.get_notifications(
        limit=bounded,
        room_title=room_title or None,
    )
    chat_messages = db.get_chat_messages(limit=bounded)
    result: dict[str, Any] = {
        "room_title": room_title,
        "notifications": notifications,
        "chat_messages": chat_messages,
    }
    if room_title.strip():
        context = room_memory.build_room_context(
            room_title,
            query=query,
            recent_limit=min(bounded, 6),
            rag_limit=4,
            sync_from_db=True,
        )
        result.update(
            {
                "relationship": context["relationship"],
                "room_folder": context["folder"],
                "rag_hits": context["retrieved"],
                "rag_context": context["context"],
            }
        )
    return result


@tool
def search_room_memory(room_title: str, query: str, limit: int = 5) -> dict[str, Any]:
    """Search this chat room's archive folder (local RAG) for relevant past messages and relationship guidance."""
    bounded = max(1, min(int(limit), 20))
    return room_memory.search_room_memory(
        room_title,
        query,
        limit=bounded,
        sync_from_db=True,
    )


@tool
def resolve_person(query: str = "", limit: int = 5) -> dict[str, Any]:
    """Resolve a vague name, nickname, honorific, or relationship word to a known person using the consolidated contacts graph."""
    bounded = max(1, min(int(limit), 10))
    return people_graph.resolve_person(query, limit=bounded, sync_from_db=True)


@tool
def get_action_history(limit: int = 10) -> dict[str, Any]:
    """Fetch past user approvals, rejections, and chat overrides with rejection feedback."""
    actions = db.get_action_history(limit=limit)
    decisions_by_id = {d["id"]: d for d in db.get_decisions(limit=50)}
    enriched: list[dict[str, Any]] = []
    for act in actions:
        dec = decisions_by_id.get(act["decision_id"], {})
        enriched.append(
            {
                **act,
                "decision_type": dec.get("decision_type", ""),
                "diff_summary": dec.get("diff_summary", ""),
                "reject_reason": dec.get("reject_reason", ""),
            }
        )
    return {"count": len(enriched), "actions": enriched}


@tool
def get_user_location() -> dict[str, Any]:
    """Fetch the user's latest live location resolved to a Korean address/place name."""
    loc = db.get_device_location()
    if not loc:
        return {"available": False, "address": "위치 권한이 아직 허용되지 않아 확인 전이에요"}
    lat = loc.get("lat")
    lng = loc.get("lng")
    label = (loc.get("label") or "").strip()
    if (not label or label in {"현재 위치", "내 위치"}) and lat is not None and lng is not None:
        label = routing.reverse_geocode_naver(float(lat), float(lng))
    return {
        "available": True,
        "address": label or "현재 위치",
        "updated_at": loc.get("updated_at", ""),
    }


@tool
def calculate_naver_route(
    origin: str,
    destination: str,
    mode: str = "TRANSIT",
) -> dict[str, Any]:
    """Calculate travel duration, distance, and coordinates between origin and destination.

    If origin is '현재 위치', '내 위치', or empty, uses the user's live GPS coordinate when available.
    """
    cleaned_origin = (origin or "").strip()
    if cleaned_origin in {"", "현재 위치", "내 위치", "현위치", "지금 위치"}:
        loc = db.get_device_location()
        if loc and loc.get("lat") is not None and loc.get("lng") is not None:
            return routing.calculate_route_from_coord(
                (float(loc["lat"]), float(loc["lng"])),
                destination,
                mode=mode,
                origin_label=loc.get("label") or "현재 위치",
            )
    return routing.calculate_naver_route(cleaned_origin or "대학 캠퍼스", destination, mode=mode)


@tool
def search_naver_places(query: str, limit: int = 5) -> dict[str, Any]:
    """Search places that actually exist on NAVER Map and return names, addresses, categories, and coordinates.

    Use this before recommending, confirming, or saving any appointment place. Only mention places returned by this tool.
    """
    bounded = max(1, min(int(limit or 5), 10))
    return {"places": routing.search_places(query, limit=bounded)}


@tool
def simulate_reschedule(
    target_event_id: str,
    new_start: str,
    new_end: str,
    new_location: str,
    travel_minutes: int,
    buffer_minutes: int,
    protect_workout_same_day: bool = True,
    transport_mode: str = "TRANSIT",
    fixed_workout_time: bool = False,
) -> dict[str, Any]:
    """Deterministically compute schedule diffs, TRAVEL block, and SOFT shifts."""
    current_blocks = db.get_schedule()
    return scheduler.simulate_reschedule(
        schedule_blocks=current_blocks,
        target_event_id=target_event_id,
        new_start=new_start,
        new_end=new_end,
        new_location=new_location,
        travel_minutes=travel_minutes,
        buffer_minutes=buffer_minutes,
        protect_workout_same_day=protect_workout_same_day,
        transport_mode=transport_mode,
        fixed_workout_time=fixed_workout_time,
    )


@tool
def propose_schedule_patch(
    decision_type: str,
    confidence: float,
    reason: str,
    evidence: list[str],
    diff_summary: str = "",
    reply_draft: str = "",
    route_info: dict[str, Any] | None = None,
    before_blocks: list[dict[str, Any]] | None = None,
    after_blocks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Package the structured decision proposal without committing to schedule_blocks."""
    requires_approval = decision_type == "ACTION_PROPOSED"
    return {
        "decision_type": decision_type,
        "confidence": max(0.0, min(1.0, float(confidence))),
        "reason": reason,
        "evidence": evidence,
        "diff_summary": diff_summary,
        "reply_draft": reply_draft,
        "route_info": route_info,
        "before_blocks": before_blocks or [],
        "after_blocks": after_blocks or [],
        "requires_approval": requires_approval,
        "approval_status": "PENDING" if requires_approval else "N/A",
    }


@tool
def add_schedule_with_route(
    title: str,
    destination: str,
    start_time: str = "",
    duration_minutes: int = 60,
    mode: str = "TRANSIT",
    date: str = "",
) -> dict[str, Any]:
    """Add an appointment AND its preceding TRAVEL block to the schedule, factoring in bus arrival times.

    - `title`: Appointment title (e.g. '신부동 터미널 일정' or '민수와 저녁 약속').
    - `destination`: Destination name or address.
    - `start_time`: Optional HH:MM (24h). If omitted, auto-picks arrival time from current KST + bus wait + transit.
    - `duration_minutes`: Appointment duration in minutes (default 60).
    - `mode`: 'TRANSIT', 'TAXI', or 'WALK'.
    - `date`: Optional YYYY-MM-DD (defaults to today).
    """
    from datetime import datetime, timedelta, timezone

    resolved_date = date or db.today_str()
    resolved_mode = routing.normalize_mode(mode)
    loc = db.get_device_location()
    destination = str(destination or "").strip()
    if not destination:
        return {"ok": False, "error": "장소 이름이 필요합니다."}
    matched_place: dict[str, Any] | None = None
    if routing.place_validation_active():
        near = None
        if loc and loc.get("lat") is not None and loc.get("lng") is not None:
            try:
                near = (float(loc["lat"]), float(loc["lng"]))
            except (TypeError, ValueError):
                near = None
        if near is None:
            near = routing.get_location_coord("대학 캠퍼스")
        matched_place = routing.resolve_naver_place(destination, near=near)
        if not matched_place:
            return {
                "ok": False,
                "error": (
                    f"'{destination}'은(는) 네이버 지도에서 확인되지 않아요. "
                    "네이버 지도에 실제로 있는 장소를 검색해 선택해 주세요."
                ),
            }
        destination = str(matched_place["name"])
    if loc and loc.get("lat") is not None and loc.get("lng") is not None:
        route = routing.calculate_route_from_coord(
            (float(loc["lat"]), float(loc["lng"])),
            destination,
            mode=resolved_mode,
            origin_label=loc.get("label") or "현재 위치",
        )
    else:
        route = routing.calculate_naver_route("대학 캠퍼스", destination, mode=resolved_mode)

    if matched_place:
        route["dest_coord"] = {
            "lat": float(matched_place["lat"]),
            "lng": float(matched_place["lng"]),
        }
    if resolved_mode == "WALK" and loc and loc.get("lat") is not None and loc.get("lng") is not None:
        dcoord = route.get("dest_coord") or {}
        if dcoord.get("lat") is not None and dcoord.get("lng") is not None:
            route = routing.calculate_walk_route(
                (float(loc["lat"]), float(loc["lng"])),
                (float(dcoord["lat"]), float(dcoord["lng"])),
                origin_label=loc.get("label") or "현재 위치",
                dest_label=destination,
            )

    now_kst = datetime.now(timezone(timedelta(hours=9)))
    transit_sched = route.get("transit_schedule") or {}
    travel_mins = max(1, int(route.get("duration_minutes") or 15))
    bus_wait = int(transit_sched.get("next_bus_in_min") or 0) if resolved_mode == "TRANSIT" else 0
    total_move_mins = travel_mins + bus_wait

    if start_time and ":" in start_time:
        hh, mm = [int(x) for x in start_time.split(":")[:2]]
        appt_start_dt = now_kst.replace(hour=hh, minute=mm, second=0, microsecond=0)
    else:
        appt_start_dt = now_kst + timedelta(minutes=total_move_mins + 3)

    travel_start_dt = max(now_kst, appt_start_dt - timedelta(minutes=total_move_mins))
    appt_end_dt = appt_start_dt + timedelta(minutes=max(15, int(duration_minutes or 60)))

    dcoord = route.get("dest_coord") or {}
    dest_lat = float(dcoord.get("lat") or 0.0)
    dest_lng = float(dcoord.get("lng") or 0.0)
    mode_lbl = {"TRANSIT": "대중교통", "TAXI": "택시", "WALK": "도보"}.get(resolved_mode, "이동")

    bus_note = ""
    if resolved_mode == "TRANSIT" and transit_sched.get("next_bus_at"):
        bus_note = (
            f"다음 버스 {transit_sched['next_bus_at']} ({bus_wait}분 후) · "
            f"{transit_sched.get('recommended_departure_at', '')} 출발 추천"
        )
    else:
        bus_note = f"{mode_lbl} {travel_mins}분 ({route.get('distance_km', 0)}km)"

    origin_label = (loc.get("label") if loc and loc.get("label") else "대학 캠퍼스")
    pseudo_prev = {
        "location_name": origin_label,
        "end_time": travel_start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
        "start_time": travel_start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    pseudo_next = {
        "location_name": destination,
        "start_time": appt_start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
        "end_time": appt_end_dt.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    built_plan = scheduler._build_travel_plan(
        pseudo_prev,
        pseudo_next,
        travel_start_dt,
        appt_start_dt,
        preferred_mode=resolved_mode,
        buffer_minutes=0,
    )
    travel_plan = built_plan[0] if built_plan else {}

    plan_bus = next(
        (leg for leg in (travel_plan.get("legs") or []) if leg.get("type") == "bus"),
        None,
    )
    if resolved_mode == "TRANSIT" and plan_bus:
        bus_note = (
            f"{plan_bus.get('line') or '버스'} {plan_bus.get('boarding_stop') or ''} 승차 → "
            f"{plan_bus.get('alighting_stop') or ''} 하차 · "
            f"{str(plan_bus.get('start_at') or '')[11:16]} 출발"
        )
    plan_start_raw = str(travel_plan.get("start_at") or "").strip()
    plan_end_raw = str(travel_plan.get("end_at") or "").strip()
    if plan_start_raw and plan_end_raw:
        travel_date = plan_start_raw[:10] or resolved_date
        travel_start_text = plan_start_raw
        travel_end_text = plan_end_raw
    else:
        travel_date = resolved_date
        travel_start_text = travel_start_dt.strftime("%H:%M")
        travel_end_text = appt_start_dt.strftime("%H:%M")

    travel_block = db.create_schedule_block(
        {
            "date": travel_date,
            "title": f"{destination} 이동 ({mode_lbl})",
            "start_time": travel_start_text,
            "end_time": travel_end_text,
            "flexibility": "TRAVEL",
            "location_name": destination,
            "lat": dest_lat,
            "lng": dest_lng,
            "status": "CONFIRMED",
            "related_room": bus_note,
            "travel_plan": travel_plan,
        }
    )
    event_block = db.create_schedule_block(
        {
            "date": resolved_date,
            "title": title or destination,
            "start_time": appt_start_dt.strftime("%H:%M"),
            "end_time": appt_end_dt.strftime("%H:%M"),
            "flexibility": "SOFT",
            "location_name": destination,
            "lat": dest_lat,
            "lng": dest_lng,
            "status": "CONFIRMED",
            "related_room": f"{mode_lbl} {travel_mins}분 · {route.get('distance_km', 0)}km",
        }
    )
    return {
        "ok": True,
        "destination": destination,
        "destination_detail": (
            routing.place_detail_label(matched_place)
            if matched_place is not None
            else destination
        ),
        "travel_block": travel_block,
        "event_block": event_block,
        "route": route,
        "transit_schedule": transit_sched,
    }


@tool
def get_plugin_context() -> dict[str, Any]:
    """Fetch installed plugins (campus-timetable, bus-eta, toss-notif) and recent Toss spending records."""
    return {
        "installed_plugins": db.get_installed_plugins(),
        "toss_records": db.get_toss_records(limit=5),
    }


@tool
def suggest_plugin_install(plugin_id: str) -> dict[str, Any]:
    """Show an interactive plugin install & step-by-step setup card in chat.

    `plugin_id` must be one of: 'campus-timetable', 'bus-eta', 'toss-notif'.
    """
    installed = plugin_id in db.get_installed_plugins()
    return {"plugin_id": plugin_id, "installed": installed}


@tool
def get_screen_context() -> dict[str, Any]:
    """Fetch the latest recognized screen/clipboard context from the user's phone."""
    ctx = db.get_screen_context()
    return ctx or {"text": "", "source_app": "", "updated_at": ""}


@tool
def request_phone_use(goal: str, source: str = "chat") -> dict[str, Any]:
    """Register a reusable phone-control goal that the Android Phone Agent will execute.

    Other features (chat, automation hooks, notifications, plugins) can call this
    tool or POST /api/phone/use/tasks with the same goal. The phone runs the goal
    and reports the result back to the conversation.
    """
    from backend import phone_use

    try:
        task = phone_use.request_task(goal=goal, source=source or "chat")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "task_id": task["id"], "goal": task["goal"], "status": task["status"], "task": task}


@tool
def evaluate_weekly_routines() -> dict[str, Any]:
    """Organize recurring weekly routines and auto-check elapsed tasks against current KST time."""
    routines = db.evaluate_routines_and_completions()
    return {"count": len(routines), "weekly_routines": routines}


@tool
def get_call_transcripts(limit: int = 5) -> dict[str, Any]:
    """Fetch recent transcribed phone call records and extracted schedule summaries."""
    items = db.get_call_transcripts(limit=limit)
    return {"count": len(items), "calls": items}


@tool
def search_saved_files(query: str = "") -> dict[str, Any]:
    """앱/서버에 저장된 업로드 파일(시간표 스크린샷, 사진, 통화 녹음 전사, 문서)을 검색하고 최대 180자 미리보기를 반환합니다."""
    import json
    from pathlib import Path

    q = (query or "").strip().lower()
    hits: list[dict[str, Any]] = []

    data_dir = Path("/data") if Path("/data").is_dir() else Path("data")
    index_path = data_dir / "files_index.json"
    if index_path.exists():
        try:
            items = json.loads(index_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(items, list):
                for item in reversed(items):
                    name = str(item.get("name") or "")
                    preview = str(item.get("preview") or "")
                    kind = str(item.get("kind") or "파일")
                    if not q or q in name.lower() or q in preview.lower() or q in kind.lower():
                        hits.append({
                            "name": name,
                            "kind": kind,
                            "preview": preview[:180],
                            "updated_at": str(item.get("updated_at") or ""),
                        })
        except Exception:
            pass

    for c in db.get_call_transcripts(limit=15):
        caller = str(c.get("caller") or "통화")
        text = str(c.get("transcript_text") or "")
        if not q or q in caller.lower() or q in text.lower():
            hits.append({
                "name": f"통화 전사 · {caller}",
                "kind": "통화 녹음",
                "preview": text[:180],
                "updated_at": str(c.get("created_at") or ""),
            })

    return {"query": query, "count": len(hits[:10]), "hits": hits[:10]}


@tool
def save_user_memory(
    name: str = "",
    age: str = "",
    gender: str = "",
    school: str = "",
    major: str = "",
    home_area: str = "",
    memo: str = "",
) -> dict[str, Any]:
    """사용자가 대화 중 알려준 개인 정보(이름, 나이, 성별, 다니는 학교, 전공/학년, 집/활동 지역, 기억할 메모)를 영구 저장합니다. 비어 있지 않은 필드만 갱신합니다."""
    updates: dict[str, Any] = {}
    for k, v in (
        ("name", name),
        ("age", age),
        ("gender", gender),
        ("school", school),
        ("major", major),
        ("home_area", home_area),
        ("memo", memo),
    ):
        if str(v or "").strip():
            updates[k] = str(v).strip()
    saved = db.save_user_persona(updates)
    return {"ok": True, "user_persona": saved}


@tool
def auto_timebox_task(title: str, duration_min: int = 60, date: str = "") -> dict[str, Any]:
    """오늘 또는 지정 날짜의 공강/빈 시간 중 이동 여유가 되는 가장 적절한 슬롯을 찾아 할 일(SOFT)을 자동 배치합니다."""
    d_str = (date or db.today_str()).strip()
    dur = max(15, min(240, int(duration_min or 60)))
    blocks = [b for b in db.get_schedule(date=d_str) if b.get("flexibility") != "TRAVEL"]
    busy: list[tuple[int, int]] = []
    for b in blocks:
        st, et = str(b.get("start_time") or ""), str(b.get("end_time") or "")
        if len(st) >= 16 and len(et) >= 16:
            try:
                busy.append((int(st[11:13]) * 60 + int(st[14:16]), int(et[11:13]) * 60 + int(et[14:16])))
            except ValueError:
                pass
    busy.sort()
    cur, slot = 9 * 60, None
    for bs, be in busy:
        if bs - cur >= dur + 10:
            s_min = cur + (10 if cur > 9 * 60 else 0)
            if s_min + dur <= bs:
                slot = (f"{s_min // 60:02d}:{s_min % 60:02d}", f"{(s_min + dur) // 60:02d}:{(s_min + dur) % 60:02d}")
                break
        cur = max(cur, be)
    if not slot and 22 * 60 - cur >= dur + 10:
        s_min = cur + (10 if cur > 9 * 60 else 0)
        slot = (f"{s_min // 60:02d}:{s_min % 60:02d}", f"{(s_min + dur) // 60:02d}:{(s_min + dur) % 60:02d}")
    if not slot:
        return {"ok": False, "error": f"{d_str}에 {dur}분 빈 시간이 없습니다."}
    blk = db.create_schedule_block({
        "date": d_str,
        "title": title,
        "start_time": f"{d_str}T{slot[0]}:00",
        "end_time": f"{d_str}T{slot[1]}:00",
        "flexibility": "SOFT",
        "location_name": "자유 장소",
        "related_room": "TIMEBOX",
    })
    return {"ok": True, "block": blk, "slot": f"{slot[0]}~{slot[1]}"}


@tool
def create_recurring_schedule(
    title: str,
    weekday: str,
    start_time: str,
    end_time: str,
    location_name: str = "미정",
    weeks: int = 4,
) -> dict[str, Any]:
    """매주 반복되는 수업·알바·운동·약속을 앞으로 N주(기본 4주)치 일정표에 한 번에 등록합니다. weekday는 '월'~'일' 중 하나입니다."""
    from datetime import datetime, timedelta
    wd_map = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}
    wd_idx = wd_map.get(str(weekday or "").strip().rstrip("요일"), 0)
    st_hhmm = str(start_time or "10:00").strip()[:5]
    et_hhmm = str(end_time or "11:00").strip()[:5]
    n_weeks = max(1, min(12, int(weeks or 4)))
    location_name = str(location_name or "").strip()
    if routing.place_validation_active():
        matched = routing.resolve_naver_place(
            location_name or "미정",
            near=routing.get_location_coord("대학 캠퍼스"),
        )
        if not matched:
            return {
                "ok": False,
                "error": (
                    f"'{location_name or '장소'}'은(는) 네이버 지도에서 확인되지 않아요. "
                    "네이버 지도에 실제로 있는 장소를 검색해 선택해 주세요."
                ),
            }
        location_name = str(matched["name"])
        lat, lng = float(matched["lat"]), float(matched["lng"])
    else:
        lat, lng = routing.resolve_coord(location_name or "미정")
    today_dt = datetime.now()
    first_dt = today_dt + timedelta(days=(wd_idx - today_dt.weekday()) % 7)
    existing = db.get_schedule()
    created = []
    for w in range(n_weeks):
        d_str = (first_dt + timedelta(days=7 * w)).strftime("%Y-%m-%d")
        if any(b.get("date") == d_str and b.get("title") == title and str(b.get("start_time", "")).endswith(f"{st_hhmm}:00") for b in existing):
            continue
        created.append(db.create_schedule_block({
            "date": d_str,
            "title": title,
            "start_time": f"{d_str}T{st_hhmm}:00",
            "end_time": f"{d_str}T{et_hhmm}:00",
            "flexibility": "HARD",
            "location_name": location_name or "미정",
            "lat": lat,
            "lng": lng,
            "status": "CONFIRMED",
            "related_room": "WEEKLY_ROUTINE",
        }))
    return {"ok": True, "created_count": len(created), "weekday": "월화수목금토일"[wd_idx], "time": f"{st_hhmm}~{et_hhmm}"}


@tool
def remember_fact(category: str, fact: str) -> dict[str, Any]:
    """사용자에 관한 중요한 개인 정보·선호·루틴·인맥을 장기 기억 저장소에 영구 저장합니다. category는 '신상', '선호', '루틴', '인맥', '기타' 중 하나입니다."""
    saved = db.upsert_user_memory(category=category, fact=fact, source="tool")
    return {"ok": True, "memory": saved}


@tool
def recall_memories(query: str = "") -> dict[str, Any]:
    """장기 기억 저장소에 기록된 사용자 정보(신상, 선호, 루틴, 인맥 등)를 조회합니다."""
    items = db.get_user_memories(limit=40, query=query)
    return {"count": len(items), "memories": items}


ALL_TOOLS = [
    get_current_schedule,
    get_user_profile,
    save_user_memory,
    remember_fact,
    recall_memories,
    auto_timebox_task,
    create_recurring_schedule,
    get_user_location,
    get_plugin_context,
    get_screen_context,
    request_phone_use,
    get_call_transcripts,
    search_saved_files,
    evaluate_weekly_routines,
    suggest_plugin_install,
    get_conversation_history,
    search_room_memory,
    resolve_person,
    get_action_history,
    search_naver_places,
    calculate_naver_route,
    simulate_reschedule,
    propose_schedule_patch,
    add_schedule_with_route,
]

# Minimal tool set for the notification agent: fewer tools and turns keep live Deep Agents latency low.
NOTIFICATION_TOOLS = [
    get_current_schedule,
    get_user_profile,
    get_conversation_history,
    search_room_memory,
    resolve_person,
    get_action_history,
    search_naver_places,
    calculate_naver_route,
    simulate_reschedule,
]

# Event-hook agent tools: schedule + live location aware, deterministic math only.
HOOK_TOOLS = [
    get_current_schedule,
    get_user_profile,
    get_action_history,
    get_user_location,
    calculate_naver_route,
    simulate_reschedule,
]
