"""DeepSeek V4.1 Flash chat model factory."""

from __future__ import annotations

import os

from langchain_openai import ChatOpenAI

from backend.config import settings


def is_live_llm_configured() -> bool:
    """True only when the agent is not forced mock and a real DeepSeek key exists."""
    return settings.AGENT_MODE != "mock" and settings.has_deepseek_key


def get_llm(streaming: bool = True, timeout: float | None = None) -> ChatOpenAI:
    """Build the shared PulseRoute chat model."""
    return ChatOpenAI(
        model=settings.DEEPSEEK_MODEL,
        api_key=settings.DEEPSEEK_API_KEY or "mock-key",
        base_url=settings.DEEPSEEK_BASE_URL,
        temperature=0.1,
        streaming=streaming,
        timeout=float(timeout if timeout is not None else settings.LLM_TIMEOUT_SECONDS),
        max_retries=0 if timeout is not None else max(0, int(os.getenv("LLM_MAX_RETRIES", "1"))),
    )
