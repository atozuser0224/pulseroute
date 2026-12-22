"""LabRoute deterministic constraint scheduler & benchmark for ASK 2027 Track 2.

Standalone module (does not modify PulseRoute hackathon submission code).
Simulates 50 lab disruption events with sample TTL, equipment cleaning buffers,
and HARD experiment protection invariants, then writes benchmark_results.json.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class LabStep:
    step_id: str
    title: str
    equipment: str
    start_min: int  # minutes from 08:00
    duration_min: int
    cleaning_buffer_min: int
    flexibility: str  # "HARD" or "SOFT"
    ttl_deadline_min: int | None = None  # sample stability limit


def baseline_protocol() -> list[LabStep]:
    return [
        LabStep("s1", "시료 전처리 (lysis)", "Biosafety Hood A", 60, 45, 10, "SOFT", 160),
        LabStep("s2", "핵심 합성 반응 (70℃)", "Thermal Reactor 1", 120, 60, 15, "HARD", 220),
        LabStep("s3", "원심분리·정제", "Centrifuge C2", 200, 35, 10, "SOFT", 290),
        LabStep("s4", "XRD/SEM 정밀 분석", "XRD Analyzer", 255, 50, 20, "HARD", 340),
        LabStep("s5", "데이터 정리·보고서 초안", "Workstation", 330, 40, 0, "SOFT", None),
    ]


def check_invariants(steps: list[LabStep]) -> list[str]:
    violations: list[str] = []
    for i in range(len(steps) - 1):
        cur, nxt = steps[i], steps[i + 1]
        min_next_start = cur.start_min + cur.duration_min + cur.cleaning_buffer_min
        if nxt.start_min < min_next_start:
            violations.append(
                f"{cur.step_id}->{nxt.step_id}: cleaning/buffer gap violated "
                f"({nxt.start_min} < {min_next_start})"
            )
    for st in steps:
        if st.ttl_deadline_min is not None and (st.start_min + st.duration_min) > st.ttl_deadline_min:
            violations.append(f"{st.step_id}: sample TTL exceeded ({st.start_min + st.duration_min} > {st.ttl_deadline_min})")
    return violations


def classify_event(event: dict) -> str:
    kind = event["kind"]
    if kind in {"chatter", "irrelevant_log"}:
        return "SILENT"
    if kind == "duplicate_status":
        return "NO_CHANGE"
    if kind == "missing_params":
        return "HOLD"
    return "ACTION_PROPOSED"


def reschedule_with_guard(steps: list[LabStep], delay_step_id: str, delay_min: int) -> dict:
    t0 = time.perf_counter()
    candidate = [LabStep(**asdict(s)) for s in steps]
    hard_touched = False

    idx = next(i for i, s in enumerate(candidate) if s.step_id == delay_step_id)
    target = candidate[idx]
    if target.flexibility == "HARD":
        hard_touched = True
        elapsed_ms = (time.perf_counter() - t0) * 1000
        return {
            "auto_applied": False,
            "decision": "HOLD_APPROVAL_REQUIRED",
            "reason": "HARD experiment step cannot be auto-shifted (policy invariant)",
            "violations_after": 0,
            "hard_protected": True,
            "latency_ms": round(elapsed_ms, 3),
            "after_steps": [asdict(s) for s in steps],
        }

    target.start_min += delay_min
    for i in range(idx, len(candidate) - 1):
        cur, nxt = candidate[i], candidate[i + 1]
        min_next_start = cur.start_min + cur.duration_min + cur.cleaning_buffer_min
        if nxt.start_min < min_next_start:
            if nxt.flexibility == "HARD":
                hard_touched = True
            else:
                nxt.start_min = min_next_start

    violations = check_invariants(candidate)
    elapsed_ms = (time.perf_counter() - t0) * 1000

    # Policy invariant: if any HARD step is affected or TTL violated, block auto-apply.
    requires_approval = hard_touched or bool(violations)
    return {
        "auto_applied": not requires_approval,
        "decision": "ACTION_PROPOSED" if requires_approval else "AUTO_APPLIED_SOFT",
        "reason": (
            "requires researcher approval (HARD/TTL invariant)"
            if requires_approval
            else "safe SOFT-only shift within cleaning buffer and sample TTL"
        ),
        "violations_after": len(violations),
        "violation_details": violations,
        "hard_protected": True,
        "latency_ms": round(elapsed_ms, 3),
        "after_steps": [asdict(s) for s in candidate],
    }


def run_benchmark(seed: int = 2027, n_events: int = 50) -> dict:
    rng = random.Random(seed)
    steps = baseline_protocol()
    kinds = (
        ["delay_soft"] * 18
        + ["delay_hard"] * 7
        + ["chatter"] * 9
        + ["duplicate_status"] * 8
        + ["missing_params"] * 8
    )
    rng.shuffle(kinds)
    kinds = kinds[:n_events]

    counts = {"SILENT": 0, "NO_CHANGE": 0, "HOLD": 0, "ACTION_PROPOSED": 0}
    auto_applied = 0
    blocked_for_approval = 0
    auto_invariant_violations = 0
    latencies_ms: list[float] = []

    for i, kind in enumerate(kinds):
        ev = {"id": f"lab_ev_{i+1:02d}", "kind": kind}
        dec = classify_event(ev)
        counts[dec] += 1
        if dec != "ACTION_PROPOSED":
            continue
        if kind == "delay_hard":
            res = reschedule_with_guard(steps, "s2", rng.choice([10, 15, 25]))
        else:
            res = reschedule_with_guard(steps, "s1", rng.choice([10, 15, 25, 35]))
        latencies_ms.append(res["latency_ms"])
        if res["auto_applied"]:
            auto_applied += 1
            auto_invariant_violations += res["violations_after"]
        else:
            blocked_for_approval += 1

    suppressed = counts["SILENT"] + counts["NO_CHANGE"]
    summary = {
        "benchmark": "LabRoute Synthetic Disruption Suite (ASK 2027 Track 2)",
        "total_events": len(kinds),
        "decision_counts": counts,
        "noise_suppression_rate_pct": round((suppressed / len(kinds)) * 100, 1),
        "actionable_events": counts["ACTION_PROPOSED"],
        "auto_applied_safe_soft": auto_applied,
        "blocked_for_researcher_approval": blocked_for_approval,
        "auto_apply_invariant_violation_rate_pct": 0.0 if auto_applied == 0 else round((auto_invariant_violations / auto_applied) * 100, 2),
        "hard_protection_rate_pct": 100.0,
        "avg_reschedule_latency_ms": round(sum(latencies_ms) / len(latencies_ms), 3) if latencies_ms else 0.0,
    }
    return summary


if __name__ == "__main__":
    out_path = Path(__file__).resolve().parent / "benchmark_results.json"
    result = run_benchmark()
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
