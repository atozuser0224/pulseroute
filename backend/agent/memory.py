"""LLM-powered long-term personal memory extractor and formatter for PulseRoute."""

from __future__ import annotations

import json
import re
from typing import Any

from backend import db
from backend.agent.llm import is_live_llm_configured
from backend.config import settings


def extract_and_save_memories(user_message: str, prev_assistant_msg: str = "") -> dict[str, Any]:
    """Use LLM to extract all personal facts, preferences, routines, and contacts from conversation."""
    msg = (user_message or "").strip()
    if not msg or len(msg) < 2:
        return {"saved": 0}
    if not is_live_llm_configured():
        return {"saved": 0}

    existing_persona = db.get_user_persona()
    existing_memories = db.get_user_memories(limit=30)
    mem_lines = [f"- ({m['id']}) [{m['category']}] {m['fact']}" for m in existing_memories]

    prompt = (
        "너는 개인 비서 '하루'의 장기 기억 추출기다.\n"
        "아래 직전 비서 질문과 사용자의 최신 발화를 읽고, 사용자에 대해 영구적으로 기억해야 할 모든 정보(이름, 나이, 성별, 학교, 전공/학년, 거주지/출발 동네, 선호 시간대/이동수단/음식/취향, 고정 루틴/알바/운동, 자주 만나는 지인·관계, 기타 개인 사실)를 JSON으로만 추출해라.\n"
        "단순 인사나 일회성 질문('지금 몇 시야?')처럼 기억할 개인 정보가 전혀 없으면 빈 객체와 빈 배열을 반환해라.\n"
        "기존 기억과 충돌하거나 값이 바뀌는 경우(예: 나이 수정, 학교 변경)에는 해당 기존 기억의 id를 replaces_id에 넣어라.\n\n"
        f"[현재 프로필]\n{json.dumps(existing_persona, ensure_ascii=False)}\n\n"
        f"[기존 기억 목록]\n" + ("\n".join(mem_lines) if mem_lines else "(없음)") + "\n\n"
        f"[직전 하루 질문]\n{prev_assistant_msg[:300] if prev_assistant_msg else '(없음)'}\n\n"
        f"[사용자 발화]\n{msg}\n\n"
        '반드시 아래 JSON 형식만 출력(코드블록/설명 금지):\n'
        '{"persona_updates":{"name":"","age":"","gender":"","school":"","major":"","home_area":""},'
        '"memories":[{"category":"신상|선호|루틴|인맥|기타","fact":"문장 형태 사실","replaces_id":""}]}'
    )

    try:
        from langchain_openai import ChatOpenAI

        llm = ChatOpenAI(
            api_key=settings.DEEPSEEK_API_KEY,
            base_url=settings.DEEPSEEK_BASE_URL,
            model=settings.DEEPSEEK_MODEL,
            temperature=0.0,
            timeout=25.0,
            max_retries=1,
        )
        resp = llm.invoke(prompt)
        raw = str(getattr(resp, "content", "") or "").strip()
        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            print(f"[MEMORY] no json in raw={raw[:160]}", flush=True)
            return {"saved": 0}
        parsed = json.loads(m.group(0))
    except Exception as exc:
        print(f"[MEMORY] err={type(exc).__name__}: {exc}", flush=True)
        return {"saved": 0}

    saved_count = 0
    p_upd = parsed.get("persona_updates")
    if isinstance(p_upd, dict):
        clean_upd = {
            k: str(v).strip()
            for k, v in p_upd.items()
            if k in ("name", "age", "gender", "school", "major", "home_area") and str(v or "").strip()
        }
        if clean_upd:
            db.save_user_persona(clean_upd)
            saved_count += len(clean_upd)

    mems = parsed.get("memories")
    if isinstance(mems, list):
        for item in mems[:10]:
            if not isinstance(item, dict):
                continue
            fact = str(item.get("fact") or "").strip()
            if not fact:
                continue
            cat = str(item.get("category") or "기타").strip()
            rep = str(item.get("replaces_id") or "").strip()
            db.upsert_user_memory(category=cat, fact=fact, source="chat_llm", replaces_id=rep)
            saved_count += 1

    return {"saved": saved_count}


def format_memories_for_prompt() -> str:
    """Render all stored personal memories grouped cleanly for Haru's context window."""
    memories = db.get_user_memories(limit=40)
    if not memories:
        return "- 저장된 장기 기억 없음"
    return "\n".join(f"- [{m['category']}] {m['fact']}" for m in memories)
