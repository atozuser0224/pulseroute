"""Batch CLI verification runner for PulseRoute scenarios 01-05 + Pi chat SSE."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.config import settings  # noqa: E402
from backend.main import app  # noqa: E402


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append({"event": event_name, "data": json.loads("\n".join(data_lines))})
    return events


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")

    results: list[tuple[str, str, bool, str]] = []
    with TestClient(app) as client:
        # Clean reset before running verification suite
        r = client.post("/api/reset")
        assert r.status_code == 200

        # Scenario 01: Venue change + transit reschedule (Profile A)
        client.post("/api/reset")
        r1 = client.post("/api/scenarios/scn_1_reschedule/run")
        assert r1.status_code == 200
        d1 = r1.json()["decision"]
        after1 = {b["id"]: b for b in d1["after_blocks"]}
        today_s = after1["blk_dinner"]["date"]
        ok1 = (
            d1["decision_type"] == "ACTION_PROPOSED"
            and after1["blk_dinner"]["location_name"] == "신부동 터미널"
            and after1["blk_dinner"]["start_time"] >= f"{today_s}T19:05:00"
            and "blk_travel_blk_dinner" in after1
            and after1["blk_workout"]["date"] == today_s
            and after1["blk_workout"]["start_time"] > f"{today_s}T21:00:00"
        )
        results.append(("01", "장소 변경 + 동선 재계산", ok1, f"{d1['decision_type']} (19:20, 운동 당일 이동)"))

        # Scenario 02: Silent noise
        r2 = client.post("/api/scenarios/scn_2_silent_noise/run")
        assert r2.status_code == 200
        d2 = r2.json()["decision"]
        ok2 = d2["decision_type"] == "SILENT" and d2["requires_approval"] is False
        results.append(("02", "단톡방 빈말 · 남들 약속 무시", ok2, d2["decision_type"]))

        # Scenario 03: Duplicate confirmation -> reset so initial schedule matches 19:00 천안역
        client.post("/api/reset")
        r3 = client.post("/api/scenarios/scn_3_duplicate/run")
        assert r3.status_code == 200
        d3 = r3.json()["decision"]
        ok3 = d3["decision_type"] == "NO_CHANGE"
        results.append(("03", "중복 확인 알림 무시", ok3, d3["decision_type"]))

        # Scenario 04: Missing info -> HOLD
        r4 = client.post("/api/scenarios/scn_4_hold_missing/run")
        assert r4.status_code == 200
        d4 = r4.json()["decision"]
        ok4 = d4["decision_type"] == "HOLD" and bool(d4["reply_draft"])
        results.append(("04", "정보 부족 보류 (HOLD)", ok4, d4["decision_type"]))

        # Scenario 05: Reject + Profile B personalization
        client.post("/api/reset")
        r5 = client.post("/api/scenarios/scn_5_reject_and_personalize/run")
        assert r5.status_code == 200
        decs5 = r5.json()["decisions"]
        d5_first, d5_second = decs5[0], decs5[1]
        after5 = {b["id"]: b for b in d5_second["after_blocks"]}
        ok5 = (
            d5_first["approval_status"] == "REJECTED"
            and d5_second["decision_type"] == "ACTION_PROPOSED"
            and after5["blk_dinner"]["start_time"].endswith("19:00:00")
            and after5["blk_workout"]["start_time"].endswith("21:00:00")
        )
        results.append(("05", "거절 이력 + 프로필 B 정시 도착", ok5, "REJECTED -> ACTION_PROPOSED (19:00 정시)"))

        # Pi Chat SSE smoke test
        client.post("/api/reset")
        client.post("/api/scenarios/scn_1_reschedule/run")
        sse_resp = client.post("/api/chat/stream", json={"message": "택시로 다시 계산"})
        assert sse_resp.status_code == 200
        events = _parse_sse_events(sse_resp.text)
        event_names = [e["event"] for e in events]
        dec_events = [e["data"] for e in events if e["event"] == "decision"]
        ok_chat = (
            "tool_start" in event_names
            and "tool_end" in event_names
            and "token" in event_names
            and "decision" in event_names
            and "done" in event_names
            and bool(dec_events)
            and any(b["start_time"].endswith("19:00:00") for b in dec_events[0]["after_blocks"])
        )
        results.append(("SSE", "Pi 대화창 택시 재계산", ok_chat, "19:00 정시 제안 스트리밍"))

        # Check trace download endpoint
        trace_id = dec_events[0]["id"] if dec_events else d1["id"]
        tr_resp = client.get(f"/api/traces/{trace_id}")
        assert tr_resp.status_code == 200

    trace_files = sorted(settings.TRACES_DIR.glob("trace_*.json"))
    all_ok = all(ok for _, _, ok, _ in results) and len(trace_files) >= 5

    print("\n=== PulseRoute 시나리오 일괄 검증 결과 ===")
    print(f"{'ID':<4} | {'시나리오':<28} | {'결과':<6} | 상세")
    print("-" * 80)
    for sid, title, ok, detail in results:
        status = "PASS" if ok else "FAIL"
        print(f"{sid:<4} | {title:<28} | {status:<6} | {detail}")
    print("-" * 80)
    print(f"Trace JSON 파일 수: {len(trace_files)}건 (경로: {settings.TRACES_DIR})")
    print(f"최종 상태: {'ALL PASS' if all_ok else 'FAILED'}\n")

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
